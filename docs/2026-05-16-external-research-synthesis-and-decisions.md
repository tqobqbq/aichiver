# 外部项目对照后的阶段成果与决策记录

日期：2026-05-16

本文记录本轮阅读 `docs/external-project-research/`、对照项目历史文档和代码后的阶段成果。它不是最终实现计划，而是下一轮实现前的架构决策基线。

## 1. 本轮分析范围

本轮重点对照了三类外部项目：

- 网页归档与回放：ArchiveBox、Browsertrix Crawler、Brozzler、Common Crawl、Heritrix3、pywb、Memento、ReplayWeb.page
- 搜索引擎式 frontier 与调度：Scrapy、Apache Nutch、Apache StormCrawler、Crawler-Commons、Google robotstxt、Crawlee、Apify、Frontera、UbiCrawler、Mercator、WebGraph、Tantivy
- 搜索引擎式 crawler / index 边界补充：Norconex Web Crawler、YaCy
- focused crawling / topic relevance：ACHE
- AI 生成爬虫与结构化抽取：Crawl4AI、Firecrawl、browser-use、Stagehand、ScrapeGraphAI、Airbyte、Zyte API

同时对照了本项目已有文档与代码，包括：

- `docs/requirements-and-framework.md`
- `docs/architecture.md`
- `docs/current-state-and-architecture-debt.md`
- `docs/implementation-plan.md`
- `docs/external-project-research/webarchiver-evolution-roadmap.md`
- `docs/competitive-benchmark-and-improvement-roadmap.md`
- `docs/crawl-prioritization-research.md`
- `docs/schema.md`
- `src/webarchiver/application/frontier.py`
- `src/webarchiver/db/models.py`
- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/capture_manifest.py`
- `src/webarchiver/search/`
- `src/webarchiver/replay/`
- `src/webarchiver/route_packages/`
- `src/webarchiver/worker/`

## 2. 项目三条主线

本项目可以拆成三条主线，但不能把它们做成三个互不相干的系统。

### 主线 1：类似 Wayback Machine 的网页保存系统

目标不是简单保存一个 HTML 文件，而是建立可查询、可迁移、可解释的网页保存能力。

外部参照：

- ArchiveBox 强调多产物保存、可操作性和个人/团队归档工作流。
- Browsertrix Crawler 强调浏览器级采集、WARC/WACZ、可复现采集和质量报告。
- Brozzler 强调用真实 Chrome / Chromium 抓取动态网页、用 job / worker / crawl state 管理浏览器爬取，并配合 warcprox 写 WARC。
- Common Crawl 强调 WARC 原始证据、WAT metadata、WET text 和 URL/CDX index 的派生 corpus 分层。
- warcio 强调 Python WARC streaming IO、writer/reader 边界、record type 和 digest/header 验证。
- pywb 强调回放、重写和归档格式兼容。
- Memento / RFC 7089 强调 Original Resource、Memento、TimeGate、TimeMap 和 `Memento-Datetime` / `Link` header，让 Wayback-like replay 不只依赖 UI，也有可互操作的 HTTP 时间访问边界。
- ReplayWeb.page 强调 serverless browser replay、service worker 隔离、WACZ 和 on-demand resource loading。
- Heritrix3 强调大规模网页归档中的 frontier、scope、politeness、可观察 host queue 和可恢复运行。

对本项目的启发：

- 保存层要能支持未来重新解释，而不是只服务当次抽取。
- 回放、搜索、结构化抽取应当是保存结果上的不同解释层。
- 归档证据不等于必须保存所有页面模板。是否保存完整原始响应、截图、WARC、结构化表，应该由策略和脚本决定。
- WACZ 更适合作为 export / interchange package；内部仍应以 `capture_id`、artifact manifest、dependency index 和 lineage 管理证据。
- replay render response 应先暴露最小 URI-M 语义：已有 capture 时间进入 `Memento-Datetime`，原始 URL 进入 `Link: rel="original"`；`GET /api/replay/timemap?url=...` 提供最小 JSON TimeMap 和 link-format TimeMap，默认 JSON，`format=link` 返回 `application/link-format`，列出同一 original URL 下有 capture datetime 的 mementos，并按 capture datetime 升序排列；本轮继续在同一 endpoint 增加 `format=cdxj`，返回 `application/cdxj+plain`，以 CDXJ `urlkey timestamp json` 行暴露 URL、mime、status、memento URL、capture kind/id，作为 pywb / OutbackCDX 风格 replay lookup 的最小互操作索引；本轮也补齐 `format=ndjson`，返回 `application/x-ndjson`，一行一个 memento JSON，便于流式消费和轻量命令行处理；本轮再补齐 JSON TimeMap 的 `timegate_url` 和 `timemap_urls`，列出 JSON、link-format、CDXJ 和 NDJSON 四种表示的 URL，避免 API 客户端只能从文档推导 alternate representation；没有 `format=` 时，TimeMap 可通过 `Accept` header 选择 `application/link-format`、`application/cdxj+plain` 或 `application/x-ndjson`，按 `q=` quality values 选择最高优先级，显式 `format=` 参数优先于 `Accept`；URI-M 和 TimeGate `Link` headers 会同时暴露 JSON、link-format、CDXJ 和 NDJSON TimeMap relation；本轮继续补齐 `GET /api/replay/timegate?url=...`，支持 `Accept-Datetime` header 或 `datetime=...` query 参数，从 URL 历史中选择最接近的 memento，返回 `302`、`Location`、`Vary: accept-datetime` 和包含 original / timemap / selected memento 的 `Link`；302 response 不返回 `Memento-Datetime`，该 header 仍由 URI-M `/render` 返回；capture manifest 的 `replay.memento` descriptor 会记录 `memento_url`、`timegate_url`、`timemap_url`、`timemap_urls`、headers、original URL 和缺失原因。
- WAT/WET 适合作为派生 corpus readiness descriptor；在没有实际生成文件前，WebArchiver 应清楚标记 `wat_file_not_generated` / `wet_file_not_generated`。
- 真实 WARC 生成需要在 descriptor 中保留 writer profile、stream mode、digest algorithm、payload source 和 export endpoint，便于后续对照 warcio 做标准 record-level 验证。
- 浏览器捕获策略不应只停留在单个 `should_render` hint；对照 Brozzler 后，`FrontierStrategyDescriptor` 新增 `rendering_policy`，记录 `path_heuristics.should_render`、`browser_capture_mode=conditional`、`browser_engine=playwright` 和 `archive_proxy=not_configured`，并进入 policy snapshot / decision audit，明确当前还不是 warcprox 式 browser-native WARC capture。`browser_capture_mode=always` / `never` 现在会覆盖 frontier projection 的 `should_render`，并写入 `rendering-policy-always` / `rendering-policy-never` reason tag；attempt / decision result 会附加 `rendering_policy_evidence`，记录 `selected_for_browser` / `not_selected_for_browser` 与最终 `should_render`。
- 请求队列策略不应只隐含在 run-next 投影里；对照 Crawlee 后，`FrontierStrategyDescriptor` 新增 `queue_policy`，默认记录 `source=runtime_projection`、`queue_model=projection`、`ordering=priority`、`dedupe_scope=canonical_url`、`max_retries=3` 和 `session_pool=not_configured`，并进入 policy snapshot / decision audit，明确当前仍不是 durable request queue / session pool runtime。
- host queue 级别的 operator 诊断不应只能从单个 selected URL 反推；对照 Heritrix3 的 frontier / crawl job 可观察性后，`GET /api/frontier/next-decision` 和 `frontier_decision_audits.decision_json.frontier_queue_summary` 新增 `frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1`，按 apex host 汇总 runtime projection 的 total / eligible / blocked / suppressed / terminal / unknown、`next_eligible_at` 和 `max_priority`。这仍是 bounded runtime projection report，不是 Heritrix BDB frontier、恢复日志或持久 request queue。
- 单个 URL 的调度原因也不应只能靠 `reason_tags` 猜测；对照 Heritrix3 的 scope / frontier operator 证据后，serialized decision item 新增 `decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1`，用 `final_decision` 和 status、domain eligibility、suppression、time 四类规则说明候选为什么是 `scheduler_selectable`、`blocked`、`suppressed`、`terminal` 或 `unknown`。该字段会出现在 `GET /api/frontier/next-decision.selected` 和 `frontier_decision_audits.decision_json.candidate_snapshot.items[*]`。

### 主线 2：搜索引擎式自动迭代爬取与优先级调度

目标是建立持续扩展 URL 集合的 frontier，而不是一次性队列。

外部参照：

- Scrapy 提供 request fingerprint、scheduler、dupefilter、middleware 和扩展点。
- Apache Nutch 提供 crawl db、generate/fetch/parse/update 的批处理式 frontier 模型。
- StormCrawler 提供流式 URL 状态、拓扑和实时调度。
- Crawler-Commons 提供 robots.txt、sitemaps 和 crawler 共享组件边界；其中 sitemap parser 区分 `SiteMap` / `SiteMapIndex`，保留 `lastmod`、`changefreq`、`priority` 等 URL hint，并支持 strict base URL 校验。
- Google robotstxt / RFC 9309 强调 robots.txt parser correctness、user-agent group、`Allow` / `Disallow` 和 origin 级 access policy；`Crawl-delay` / `Request-rate` 这类生态字段适合作为 politeness hint，而不是直接调度命令。
- Crawlee 和 Apify 提供生产化队列、host 限速、session、retry、proxy 和 actor 运行模型。
- Frontera 提供独立 frontier manager、backend、queue、metadata/state 和 scoring/strategy 边界。
- UbiCrawler 提供 fully distributed crawler 的 host assignment、consistent hashing、agent membership 和 fault-tolerant ownership 边界。
- Mercator 提供 scalable crawler 的 URL frontier、URL-seen、content-seen、bounded memory、host-locality URL checksum 和 front queues / back queues 边界。
- RedisBloom 提供 Bloom / Cuckoo approximate membership 的 reserve capacity、false positive rate 和 shard sizing 边界。
- RocksDB Bloom filter 提供 disk-backed key lookup 的 `bits_per_key`、SST filter 和 "may exist / definitely absent" precheck 边界。
- RocksDB Ribbon filter、Xor filter 和 Binary fuse filter 提供 sealed / static set approximate membership 的低内存边界，适合 URL-seen 历史 segment，而不是在线追加 hot tier。
- Bigtable / HBase / Cassandra wide-row data modeling 提醒 hot frontier queue 需要 query-shaped row key / partition key：ready bucket、next eligible time、priority 和 URL id 应进入 compact hot key，trillion-scale attempt log 应与 active queue 分离。
- Apache Parquet / Apache Iceberg 提醒 trillion-scale crawl attempt evidence 应能从热行转为 columnar cold exports，用 partition spec 管理 attempt_day / shard_id，而不是长期保留 lossless raw decision JSON。
- ACHE 提供 focused crawler 的 page classifier、link classifier、hard-focus / soft-focus、online learning 和 relevance metadata 模型。

对本项目的启发：

- URL 身份、topic frontier 状态、尝试记录、crawl job 必须分层。
- frontier 不能只是“下一条 URL”的选择函数，而应成为可恢复、可审计、可暂停、可重试、可回放决策的调度系统。
- 主题命中判断、链接优先级、recrawl、trap suppression、host budget 都应进入 frontier 调度模型。
- distributed frontier ownership 不能从数据库 offset scan 临时推导；对照 UbiCrawler 后，当前先提供 host-level diagnostic partition evidence，后续再演进到 membership-aware consistent hash ring、ring version 和 worker lease。
- worker membership 变化不能只看当前 owner；对照 Rendezvous hashing、Jump Consistent Hash 和 Maglev 后，当前新增 `frontier_worker_rebalance_plan()` 和 `GET /api/frontier/worker-rebalance-plan`，在 bounded runtime projection 上比较 current / next worker set 的 HRW host owner，输出 `rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1`、worker set hash、ring version、added / removed worker、moved host / URL count、movement rate 和 bounded moved-host hash samples。sample list 同时暴露 `moved_host_sample_limit`、`moved_host_sample_count` 和 `moved_host_samples_truncated`。该诊断不返回 raw URL / raw host，limitations 包含 `sample_only`、`not_frontier_claim`、`not_worker_lease` 和 `no_failure_detector`，避免把 rebalance estimate 或 moved-host samples 误认为真实 distributed worker ownership。
- URL identity 不能只为去重服务；对照 Mercator 后，host-locality checksum 适合作为 future disk-backed URL-seen / shard scan evidence，但当前只能作为 diagnostic identity evidence，不能伪装成 URL-seen 或 content-seen store。
- URL-seen 前置层需要显式 capacity / false positive rate / shard sizing；对照 RedisBloom 和 RocksDB Bloom filter 后，当前只提供 `frontier_url_seen_filter_plan()` 容量诊断，不执行 runtime membership check，也不能替代 content-seen fingerprint。
- 大规模 URL-seen 不应永远只有一个 mutable tier；对照 RocksDB Ribbon filter、Xor filter 和 Binary fuse filter 后，sealed historical URL digest segment 更适合 static filter，但 suppress 前仍必须查 authoritative digest store。
- hot frontier queue 与 attempt log 也需要显式容量规划；对照 Bigtable / HBase / Cassandra wide row 和 RocksDB LSM key-value layout 后，当前新增 `frontier_hot_queue_storage_plan()` 和 `GET /api/frontier/hot-queue-storage-plan`，用 `cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1` 估算 `compact_hot_queue_plus_append_only_attempt_log`、`ready_row_key`、per-shard sizing 和 limitations `not_runtime_storage_engine` / `not_attempt_retention_policy`，避免把千亿/万亿级 attempt evidence 膨胀成隐式 live queue。
- 本轮继续补齐：对照 Citus distributed Postgres 的 distribution column / colocation group 边界后，新增 `frontier_citus_distribution_plan()` 和 `GET /api/frontier/citus-distribution-plan`，响应 `citus-inspired-frontier-distribution-plan-v1`。该 plan 把 `urls`、`topic_frontier_states`、`frontier_ready_queue`、`frontier_attempts` 和 `frontier_leases` 规划到 `distribution_model=citus_co_located_frontier_hot_tables_by_host_hash`，主分布列为 `host_hash_prefix`，colocation group 为 `frontier_host_locality`；`reference_table_candidates` 包含 `topic_scorer_versions`、`frontier_strategy_versions`、`route_packages`、`domain_route_packages` 和 `codebooks`。`query_routing_requirements` 要求 frontier claim / host budget 查询带上分布列，`rebalance_contract.physical_rebalance_reference=citus_rebalance_table_shards`，limitations 明确 `not_citus_extension_install`、`not_distributed_table_migration`、`not_shard_rebalance_operation`、`not_application_id_generator`、`not_cross_shard_foreign_key_validation` 和 `not_runtime_query_router`；测试 `test_frontier_citus_distribution_plan_maps_hot_tables_to_colocated_host_hash`、`test_url_citus_distribution_plan_rejects_invalid_request` 覆盖该 distribution contract。
- 本轮继续补齐：新增 `frontier_ready_queue` durable runtime table、`FrontierRunner.sync_frontier_ready_queue_item()` / `sync_frontier_ready_queue()`、`POST /api/frontier/ready-queue/sync`、`GET /api/frontier/ready-queue/claim-preview`、`POST /api/frontier/ready-queue/{ready_queue_id}/claim` 和 `POST /api/frontier/ready-queue/claim-next`，把 `frontier_ready_row_key()` 的 `shard_id + ready_bucket + ready_at + priority_desc + url_id` materialize 为可索引热队列行，并只保存 URL / state / domain ids、hash prefix、status、ready time 和 compact row-key evidence，不复制 raw URL。claim preview 会按同一 ready key 顺序读取 ready rows，让 operator 能检查热队列 claim order；当前 preview 使用 `limit + 1` bounded read，只返回前 `limit` 行，并输出 `preview_limit`、`preview_count` 和 `preview_truncated`，limitations 包含 `bounded_preview`，避免把预览页误读为完整 ready set；single-row claim 会在创建 lease / selected attempt 前重新读取当前 URL/domain/frontier state，若 domain 已 banned/paused、URL 缺失、frontier state 已 suppressed/terminal，或 `next_eligible_at` / domain cooldown 已推到未来，会拒绝 claim，更新 hot row 的 status/ready bucket/suppression hint，并写入 `row_key_json.claim_rejected.profile=cassandra-rocksdb-inspired-frontier-ready-queue-claim-rejected-v1`；仍可执行时才创建 lease / attempt 并标记 row claimed。claim-next 会 bounded 扫描 hot-key 顺序，候选扫描也会使用 `SKIP LOCKED`，并把第一个仍可 claim 的 locked candidate row 交给共享 locked candidate helper；被 claim-time revalidation 拒绝的 stale hot row 会被降级，claim-next 继续扫描后续候选。worker-bound claim-next 会先按 worker active lease 拥有的 shard 缩小 ready row scan，并在响应 `worker_shard_filter_evidence.profile=kubernetes-inspired-ready-queue-worker-shard-filter-v1` 记录 owned shard ids；claim-next limitations 包含 `locked_candidate_claim` 和 `not_single_sql_dequeue_update`。该表是把 hot queue 从 capacity diagnostic 推向 runtime claim path 的第一步；后台维护开启后会通过 `BackgroundMaintenanceService.tick_ready_queue_sync()` 周期性调用同一 bounded sync primitive，默认 `run_next()` 现在已 ready-queue-first，先从 `frontier_ready_queue` claim/execute，空队列请求路径再 bounded sync 兜底并重试，最后才进入 runtime projection fallback；当前 sync 仍不做全量 queue delete reconciliation，claim-next 仍不是数据库内单语句 dequeue/update 或完整 worker loop；failure detector 或 exactly-once queue commit 仍未完成。
- 本轮继续补齐：对照 NATS JetStream consumer pending / backlog 观察面，新增 `FrontierRunner.frontier_ready_queue_lag_profile()` 和 `GET /api/frontier/ready-queue/lag-profile`。响应 `nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1`，对 `frontier_ready_queue` 中 ready 且未 suppressed 的 queued / retry / revisit rows 执行 `limit + 1` bounded read，只聚合前 `limit` 行，输出 `oldest_ready_lag_seconds`、status counts、`shard_profiles` 和 `ready_bucket_profiles`；不返回 raw URL。limitations 包含 `bounded_ready_rows_only`、`not_exact_queue_depth`、`not_throughput_metric`、`not_worker_lease` 和 `raw_urls_not_returned`，避免把 compact backlog lag evidence 误认为精确 queue depth、worker lease 或吞吐指标。
- 本轮继续补齐：对照 Kafka log compaction 的 keyed latest state / tombstone 边界，新增 `FrontierRunner.reconcile_frontier_ready_queue()` 和 `POST /api/frontier/ready-queue/reconcile`。响应 `kafka-inspired-frontier-ready-queue-reconciliation-v1`，对 claimable hot rows 执行 `limit + 1` + `SKIP LOCKED` bounded scan，重新读取当前 URL/domain/frontier state，只把 URL deleted/missing、domain policy、suppression、terminal status 或 future `next_eligible_at` 造成的 stale rows 标记为 `stale_projection` / `suppressed` / `blocked` / terminal status，并写入 `row_key_json.reconciliation`；响应只聚合 `mutated_row_count`、`stale_reason_counts` 和 `mutated_status_counts`，不返回 raw URL。limitations 包含 `bounded_ready_rows_only`、`claimable_rows_only`、`not_full_queue_reconciliation`、`not_queue_delete` 和 `not_worker_lease`，因此它是降低热队列 stale row 压力的 bounded maintenance primitive，不是全量 queue delete、Kafka log cleaner 或 worker lease。
- ready bucket scan pressure 需要单独估算；对照 Bigtable / Cassandra row-key scan 边界后，当前新增 `frontier_ready_bucket_scan_plan()` 和 `GET /api/frontier/ready-bucket-scan-plan`，用 `bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1` 估算 `expected_rows_per_ready_bucket_per_shard`、`estimated_pages_per_ready_bucket_per_shard` 和 `scan_pressure`，limitations 包含 `uniform_distribution_assumption`、`not_runtime_queue_scan`、`not_hotspot_detector` 和 `not_worker_lease`，避免把 300 秒 bucket / 1024 shard 这类参数默认为一定可扫描。
- host/topic/priority bucket index 也需要单独估算；对照 UbiCrawler host partition 和 Cassandra compact bucket 后，当前新增 `frontier_host_priority_bucket_plan()` 和 `GET /api/frontier/host-priority-bucket-plan`，用 `ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1` 估算 `compact_host_topic_priority_bucket_index`、`estimated_active_bucket_count`、per-shard rows/bytes 和 `host_topic_priority_bucket_then_ready_row_lookup` selection boundary，limitations 包含 `not_runtime_priority_queue`、`not_runtime_queue_scan`、`not_host_budget_update`、`not_frontier_claim`、`not_crawler_execution`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`；测试 `test_frontier_host_priority_bucket_plan_estimates_compact_host_topic_priority_rows` 覆盖该容量 shape。
- attempt evidence retention 也需要显式冷热分层；对照 Apache Parquet / Apache Iceberg 后，当前新增 `frontier_attempt_retention_plan()` 和 `GET /api/frontier/attempt-retention-plan`，用 `parquet-iceberg-inspired-frontier-attempt-retention-plan-v1` 估算 `hot_attempt_rows_plus_columnar_cold_exports`、`cold_columnar_exports.partition_spec`、bounded `audit_sampling` 和 limitations `not_runtime_export_job` / `not_lossless_raw_audit_store`，避免把长期审计需求误建成无限增长的热表。对照 ScyllaDB / Apache Cassandra TimeWindowCompactionStrategy 后，该 plan 进一步返回 `hot_attempt_compaction.profile=scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1`、`time_window_compaction_with_ttl` 和 `compaction_goal=drop_expired_time_windows_without_row_by_row_delete`，limitations 增加 `not_runtime_compaction_policy`。本轮继续对照 TimescaleDB，把同一 plan 扩展出 `timescaledb_hot_store.profile=timescaledb-inspired-frontier-attempt-hot-store-plan-v1` 和 `continuous_aggregate_plan.profile=timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1`，显式记录 `hypertable_with_compressed_chunks`、`compression_policy.compress_after_days`、`retention_policy.drop_after_days`、`host_attempt_hourly_v1`、`topic_label_daily_v1`、`scorer_version_daily_kpi_v1`，并增加 limitations `not_timescaledb_extension_install`、`not_hypertable_migration` 和 `not_continuous_aggregate_creation`；测试 `test_url_attempt_retention_plan_splits_hot_rows_from_columnar_exports` 覆盖该 hot attempt compaction 和 TimescaleDB sizing hint。
- mutable frontier state update 也需要显式 compaction 边界；对照 Apache Kafka compacted log 后，当前新增 `frontier_state_log_compaction_plan()` 和 `GET /api/frontier/state-log-compaction-plan`，用 `kafka-inspired-frontier-state-log-compaction-plan-v1` 估算 keyed latest state snapshot、`uncompacted_update_head`、tombstones 和 `url_id_hash` partitioning，limitations 包含 `not_runtime_log`、`not_exactly_once_guarantee` 和 `not_attempt_history_store`，避免把一千亿级 state update 误保存在热 frontier state 表或把 compacted state 误当成完整 attempt history。
- frontier state update runtime 还需要 checkpoint / recovery tail 边界；对照 Apache Flink stateful stream processing 后，当前新增 `frontier_checkpoint_recovery_plan()` 和 `GET /api/frontier/checkpoint-recovery-plan`，用 `flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1` 估算 latest frontier state checkpoint、per-checkpoint update delta 和 recovery replay tail，limitations 包含 `not_runtime_checkpoint`、`not_worker_lease`、`not_exactly_once_guarantee` 和 `not_failure_detector`，避免把 compacted state plan 误当成可恢复 worker runtime。
- 诊断规划之外，runtime run-next 也需要稳定的 claim/update 词汇；对照 Apache StormCrawler / Nutch 的 scheduler/fetch/update stage、Frontera backend feedback 和 Crawlee request lifecycle 后，当前新增 `FrontierClaimUpdate` contract。`frontier_attempts.result_json.frontier_claim_update` 和同步 `frontier_leases.result_json.frontier_claim_update` 会记录 `profile=frontier-claim-update-contract-v1`、`scheduler_claim` / `capture_execute` / `frontier_state_update` stage names，以及 attempt terminal status 到 lease terminal status 的显式映射。`expire_stale_leases()` 也复用该 contract，把 worker loss / manual reclaim 的 expired lease 和关联 selected attempt 写成同一 stage vocabulary。它是现有同步 run-next lease/attempt 生命周期的 evidence boundary，不是新的异步 durable queue、worker lease service 或 exactly-once state update runtime。
- 对照 BullMQ stalled jobs 和 SQS visibility timeout 后，`expire_stale_leases()` 的 expired result 还会记录 `frontier_reclaim_evidence.profile=sqs-bullmq-inspired-stalled-claim-reclaim-v1`，把当前 `visibility_timeout_seconds`、bounded `reclaim_limit`、`reclaim_action=expire_claim_and_selected_attempt`、`requeues_url_immediately=false`、`at_least_once_risk=true` 和 limitations 落进 lease / attempt result。这样 operator 能看到 reclaim 可由手动 endpoint 或 in-process background maintenance 驱动，但仍不是分布式 stalled job scanner、dead-letter queue 或 lock renewal protocol。
- 本轮继续补齐：新增 Amazon SQS external research note。对照 SQS visibility timeout 后，`expire_stale_leases()` 会在过期 ready-queue claim 时查找同 URL、`crawl_status=claimed` 且 `row_key_json.claim.frontier_lease_id` 匹配的 `frontier_ready_queue` row，把它改回 `retry`、更新 `ready_at` / `ready_bucket`，并写入 `row_key_json.reclaim.profile=sqs-bullmq-inspired-ready-queue-visibility-reclaim-v1`。这让 hot queue row 不会在 worker crash 后永久 stuck claimed；limitations 仍明确没有 dead-letter queue、lock renewal protocol 或 exactly-once commit。单行 claim 与 claim-next 候选扫描现在都使用 `SKIP LOCKED`，claim-next 已走 locked candidate helper，但仍不是单语句 visibility-timeout dequeue。
- 本轮继续补齐：新增 FoundationDB external research note。对照 ordered transactional keyspace 后，ready-queue claim response 现在返回 `frontier_lease_token` 和 `frontier_lease_expires_at`，让后续 worker 可以直接续期 lease 或提交带 token 的结果；token 仍只存于 `frontier_leases`，不复制进 compact hot row。当前 claim 仍是应用层事务串联，不是 FoundationDB 式跨 key CAS；单行 claim 和 claim-next 候选扫描使用 PostgreSQL `SKIP LOCKED` 降低多 worker 竞争，claim-next 已使用 locked candidate helper，但仍不是数据库内单语句 dequeue。
- 本轮继续补齐：`FrontierRunner.sync_frontier_ready_queue()` 现在使用 `limit + 1` projection probe，只 materialize 前 `limit` 条，并返回 `projection_limit`、`projected_count` 和 `projection_truncated`。这让 ready queue 手动补热、后台 `tick_ready_queue_sync()` 和请求路径冷队列兜底都能明确表达 bounded sync 是否还有后续候选，避免十亿级 frontier 下把一次补热误判为完整队列同步。
- 本轮继续补齐：新增 `FrontierRunner.run_next_from_frontier_ready_queue()` 和 `POST /api/frontier/ready-queue/{ready_queue_id}/run-next`，作为 ready queue 到同步执行路径的 opt-in bridge。它先 claim 指定 ready row，再执行 URL；非 trial 成功 capture 会完成同一 lease / attempt、释放 host in-flight、记录 success learning event、把 ready row 移到 revisit/next eligible time；执行异常会标记 lease / attempt failed、释放 host in-flight、记录 failure learning event、把 ready row 改回 retry；trial quota blocked 会完成为 `blocked_trial_quota`，把 ready row 标为 blocked 以避免立即重复 claim；`TrialCapturedResult` 和 `ScriptExecutionResult(is_trial=True)` 都会完成同一 lease / attempt、释放 host in-flight，并把 ready row 延后为 revisit，但不把 trial capture 当作正式 frontier success 写入。返回 payload 会带 `default_run_next_source=frontier_ready_queue` 和 `claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1`，limitations 保留 `single_row_ready_queue_execution_only`、`not_single_sql_dequeue_update` 和 `not_exactly_once_commit`；默认 `/api/frontier/run-next` 已切换为 ready-queue-first，ready queue 补热可由后台维护周期性执行而不只依赖手动 endpoint 或请求兜底。默认 `/api/frontier/run-next` 也接受 `worker_id` + `worker_lease_generation`，worker-bound run-next 不会回退到 runtime projection fallback；原子多 worker claim loop / exactly-once commit 仍是后续工作。
- 本轮继续补齐：新增 Kubernetes Leases external research note，并落地 `frontier_worker_lease_plan()` / `GET /api/frontier/worker-lease-plan`。它补的是 worker/shard liveness，不是单 URL visibility timeout：future 轻量 worker lease 记录 holder identity、owned shard/host partition、lease generation、renewed/expires time 和 transition count；per-attempt commit 仍由 `frontier_leases`、attempt id 和 lease token 约束。当前 endpoint 是 capacity diagnostic；随后新增 0034 `frontier_worker_leases`、`POST /api/frontier/worker-leases/acquire` 和 `POST /api/frontier/worker-leases/{shard_id}/renew`，把 holder generation 和 heartbeat renewal 变成最小 runtime primitive。ready queue claim / claim-next / ready-row run-next / 默认 run-next 现在可选提交 `worker_id` + `worker_lease_generation`，匹配同 shard active 未过期 lease 后会在响应与 `row_key_json.claim.worker_claim_evidence.profile=kubernetes-inspired-ready-queue-worker-claim-v1` 写入 compact evidence；worker-bound claim-next 会先按 active worker lease owned shard set 过滤 hot queue scan，并返回 `worker_shard_filter_evidence.profile=kubernetes-inspired-ready-queue-worker-shard-filter-v1`；`frontier_worker_leases` 同步新增 `ix_frontier_worker_leases_worker_generation_status_expires`，支撑 `worker_id + lease_generation + status + expires_at` 的 active/unexpired lease lookup，避免 worker-bound claim-next 为找 owned shard 退化成全局 lease 或 ready row scan；ready-row run-next 还会把 evidence 透传到 execution response、attempt/lease result 和 `row_key_json.run_next`。新增 `FrontierRunner.frontier_worker_tick()` / `POST /api/frontier/worker-tick` 后，外部 worker supervisor 可以提交 `worker_id`、`shard_id` 和 `worker_lease_generation`，让系统先续约 matching active/unexpired worker lease，再执行一次同 shard worker-bound ready queue run-next；过期 generation 返回 `worker_lease_not_active`，不能被 tick 续活。响应 `profile=kubernetes-inspired-frontier-worker-tick-v1`，返回 `ran`、`no_claimable_ready_queue_item` 或 `worker_lease_not_active`，并保留 `single_synchronous_tick_only`、`not_background_worker_daemon`、`not_leader_election` 和 `not_exactly_once_worker_side_effect` limitations。worker-bound run-next 不会回退到 runtime projection fallback；`FrontierRunner(require_ready_queue_worker_lease=True)` 会启用 ready queue worker lease policy 并在 claim 路径进入数据库前强制提交 worker lease 字段，默认运行时仍兼容未提交 worker evidence 的 claim，heartbeat history 已明确不进入十亿级 hot queue row。
- 本轮继续补齐：worker lease / worker tick / worker-bound claim 的 `worker_id` 现在会在 API 和 service 边界去除首尾空白，空白 worker id 会被拒绝。该改动避免同一 worker 因输入空白差异在 `frontier_worker_leases`、`worker_claim_evidence` 和 ready queue shard ownership 查询中分裂成多个身份；不改变 lease generation、worker membership 或 claim ordering。
- 对照 Temporal Activity heartbeat 和 BullMQ lock renewal 后，当前新增 `FrontierRunner.renew_frontier_lease()` 和 `POST /api/frontier/leases/{lease_id}/renew`。它要求 matching `lease_token` 且只续期 `claimed` lease，把 `expires_at` 延长一个 lease TTL，并在 `result_json.frontier_lease_renewal.profile=bullmq-temporal-inspired-lease-renewal-v1` 写入 renewed/expires 时间、visibility timeout、token requirement 和 limitations。该 endpoint 是显式 visibility extension，不是后台 heartbeat loop、worker liveness probe 或 exactly-once commit protocol。
- 对照 Temporal 的 Activity timeout / retry 会产生重复执行风险后，terminal attempt result 现在还会写入 `frontier_result_commit.profile=temporal-inspired-frontier-result-commit-v1`，用 lease id、attempt id 和 URL id 形成 compact `commit_key`，并明确 `at_least_once_risk=true` 和 `not_exactly_once_commit`。stale lease reclaim 过期 selected attempt 时也会写入该 evidence；lease-level expired result 仍只记录通用 reclaim evidence。本轮继续补齐 0035 `frontier_result_commits`，用 `uq_frontier_result_commits_commit_key` 提供 terminal result commit 的 unique commit-key ledger；稳定主键的 PostgreSQL terminal attempt / stale-reclaimed selected attempt 会通过 `INSERT ... ON CONFLICT DO NOTHING RETURNING id` 写入 `frontier-result-commit-ledger-entry-v1` compact row，重复 key 会标记 `ledger_status=already_recorded`。这避免 duplicate commit key 并发冲突回滚 terminal attempt，但仍不是完整 worker side-effect exactly-once commit；缺少稳定 id 的兼容 evidence-only 路径仍会保留 `not_frontier_result_commit_ledger_write`，非 PostgreSQL / mock fallback 仍会用 `not_atomic_database_upsert` 标明兼容路径不是原子 upsert。
- 对照 BullMQ stalled job operator 视角后，当前新增 `FrontierRunner.frontier_lease_health_profile()` 和 `GET /api/frontier/lease-health-profile`，返回 `bullmq-sqs-inspired-frontier-lease-health-profile-v1`。它在 bounded recent lease sample 上汇总 status counts、stale / renewable claimed counts、renewal / reclaim evidence coverage 和 claimed age buckets，用于观察 lease pressure；limitations 明确它不是 full queue scan、worker liveness probe 或 dead-letter queue。
- 本轮继续补齐：`frontier_lease_health_profile()` 现在返回 `sample_coverage`，包含 `lease_limit`、`sampled_lease_count` 和 `lease_sample_truncated`。实现使用 `limit + 1` probe 判断最近 lease sample 是否还有后续行，只聚合前 `limit` 条，避免千亿次抓取后的 lease 诊断被误读为完整 queue / worker 状态。测试：`test_frontier_lease_health_profile_summarizes_bounded_claim_visibility`。
- 本轮继续补齐：对照 ACHE focused crawler 的 page/link relevance signal 和 Apache Nutch OPIC scoring 后，`frontier_ready_queue` 新增 `topic_score_bucket`（0-10 整数桶，由 `topic_hit_score // 10` clamp 得到）和 `branch_yield_score`（整数）两列，并新增 `ix_frontier_ready_queue_topic_claim_ordering` 复合索引。`sync_frontier_ready_queue_item()` 写入两列并把 `claim_ordering_evidence.profile=frontier-ready-queue-topic-aware-claim-ordering-v1` 注入 `row_key_json`，limitations 包含 `bucketed_topic_score_only`、`not_runtime_recompute_at_claim` 和 `not_replacement_for_priority_score`。`claim_next_frontier_ready_queue_item()` 与 `frontier_ready_queue_claim_preview()` 把排序键从 `(shard_id, ready_bucket, ready_at, priority_desc, url_id)` 升级为 `(shard_id, ready_bucket, topic_score_bucket DESC, branch_yield_score DESC, ready_at, priority_desc, url_id)`，让同 ready bucket 内主题相关性高、branch yield 高的 URL 优先被 claim。`ready_bucket` 仍是排序键第二位，避免低主题分 URL 被无限期插队。该改动不引入运行时主题重算、bandit 调度或 ML 训练，分桶证据也不替代 `priority_score`。
- sitemap discovery 应和 robots 一样属于调度层原语；`lastmod`、`changefreq`、`priority` 只能作为可审计 hint，不能绕过 topic relevance、host budget 或 branch yield。
- robots evaluation 应支持从已获取 body 生成结构化 policy result；本轮新增 `evaluate_robots_policy()`，返回 `allowed`、`crawl_delay_seconds`、`request_rate` 和 `source=robots_body`，并用 `RobotsPolicyResult.to_evidence_json()` 输出稳定 evidence JSON。`FrontierStrategyDescriptor` 也新增 `robots_policy`，把 `respect_allow_disallow`、`respect_crawl_delay` 和 `respect_request_rate` 写入 policy snapshot / decision audit；`run-next` 的 attempt/result audit 会记录 `robots_policy_evidence`，当前缺少持久 robots body 时明确标记 `not_evaluated` / `robots_body_not_available`。本轮继续补齐：frontier projection 会读取 `ApexDomain.notes_json["robots_txt_body"]`，用同一个 `evaluate_robots_policy()` 生成 evidence；disallowed URL 会被投影为 `robots-disallowed` suppression；allowed URL 若仍处于 `Crawl-delay` 窗口，会按同 apex 最近一次 attempt 生成 `next_eligible_at`、状态投影为 blocked，并写入 `robots-crawl-delay` reason tag；allowed URL 若触发 `Request-rate` 滑动窗口，也会投影为 blocked、写入 `robots-request-rate` reason tag，并继续保留 request-rate evidence；selected attempt/result 会记录来自 `apex_domain.notes_json.robots_txt_body` 的 allow、crawl-delay 和 request-rate evidence。
- 低相关页面的外链处理不应写死；ACHE 的 hard-focus / soft-focus 提醒我们应把“丢弃还是继续评分”作为 frontier strategy 的可审计策略字段。
- link classifier 不能只看裸 URL；对照 ACHE/Frontera 后，worker 发现链接时的 anchor、surrounding text 和 DOM region 应作为 scheduler-owned metadata 进入评分，`nav` / `aside` / `sidebar` / `related` / `comment` 等模板区域应形成可审计的负向 evidence。

### 主线 3：AI 生成站点爬虫脚本与结构化保存

目标不是让 AI 做一次抽取，而是让 AI 生成、试跑、改进站点特化逻辑。

外部参照：

- Crawl4AI 和 Firecrawl 强调面向 LLM 的抓取、清洗和结构化输出。
- browser-use 强调 AI browser agent、custom tools、结构化输出和可组合浏览器动作。
- Stagehand 强调用自然语言和受控浏览器动作结合完成网页操作。
- ScrapeGraphAI 强调用图式/任务式结构组织抽取。
- Trafilatura 强调正文抽取、metadata extraction 和 boilerplate removal，可作为 WET-like 派生文本层参考。
- Mozilla Readability 强调 reader-mode 主体内容抽取、metadata 和 readerability 预检查。
- jusText 强调 paragraph-level boilerplate removal、stoplist 和语言配置。
- readability-lxml 强调 Python/lxml 生态里的 article summary 与 main body extractor。
- Airbyte 强调 connector spec、schema、运行协议和治理。
- Zyte API 强调托管式提取、反封锁和浏览器升级能力。

对本项目的启发：

- AI 输出不应长期以一段任意 Python 作为唯一真相。
- 更稳的方向是：AI 先生成站点画像、路由规则、抽取 schema、动作计划和能力需求，再由平台编译或执行。
- 但本项目仍然保留脚本优先的现实路径：当声明式 spec 无法覆盖复杂站点时，脚本仍是执行单元。
- browser-use 的 custom tools / structured output 路径进一步说明，AI 站点自动化不应只有“生成 Python 脚本”一种中间形态；WebArchiver 后续应把 browser action plan、工具清单、结构化输出 schema 和 trial acceptance 连接起来。
- Trafilatura、Mozilla Readability、jusText 和 readability-lxml 提醒 search index 和 AI trial 输入不应默认使用 raw HTML preview；至少应有 readable-text fallback，并在后续把正式抽取器版本写入派生文本 metadata。

## 3. 本轮已确认的用户决策

### 决策 1：下一阶段先做 Frontier 调度成熟化

下一轮实现优先级确定为 Frontier，而不是先做 AI Generated Spec v1 或 Replay/WACZ。

原因：

- 没有成熟 frontier，网页保存会退化成低质量囤积。
- 没有成熟 frontier，主题命中学习没有稳定的反馈入口。
- 没有成熟 frontier，AI 生成脚本的效果也难以被统一评估，因为系统缺少统一的 URL 选择、尝试记录和收益衡量。

因此下一阶段的核心不是“多爬一些 URL”，而是把调度状态、尝试、预算、恢复和学习闭环做成平台能力。

### 决策 2：落盘保存的信息由 AI 生成脚本决定

此前分析中曾提出“原始证据默认保留，模板噪声 suppression 放在抽取层”。该假设已被修正。

新的项目决策是：

- 落盘保存什么，由 AI 决定生成的脚本或路由包负责。
- 脚本可以只保存对目标有用的信息，而不是强制保存完整网页模板。
- AI 可以根据需要为结构化信息建立新表。
- 平台职责是提供受控持久化、DDL 门控、审计、试跑隔离和可追踪元数据，而不是强制所有站点都进入同一种 capture artifact 形态。

这意味着主线 1 的“保存系统”在本项目中不是传统 Wayback 的完整网页镜像优先，而是“由站点特化脚本决定保存证据和结构化信息”的保存系统。对重要页面，脚本仍可选择保存完整响应、截图、WARC 或 replay 产物；对模板噪声极重但结构化字段明确的站点，脚本可以选择只保存结构化记录和必要证明材料。

### 决策 3：运行中学习可以自动生效，但必须保留可审查记录

此前建议是“new spec -> trial -> review -> promote”作为统一链路。该建议需要放宽。

新的项目决策是：

- 低风险的 scorer 参数、链接优先级、主题判断阈值、host/branch 质量分等运行中学习结果可以自动生效。
- 自动生效不等于不记录。
- 未审查的信息必须保留记录，后续可以追加审查。
- 已经审查过的信息也必须保留记录，并且允许再次审查。
- 审查不是一次性覆盖，而是追加式事件流。

因此学习闭环要区分两类对象：

- 可自动生效的调度/评分参数。
- 必须经过 trial、review 和 release 治理。

## 4. 当前代码与目标的差距

### 4.1 Frontier 已有基础，已进入调度事实分层 v1

当前已有基础：

- `topic_frontier_states` 已承载 topic priority、topic score、uncertainty、retry/revisit、suppression 等字段。
- `FrontierRunner` 已能从 URL、域名和 frontier state 投影出下一批候选。
- domain budget、cooldown、lease、decision audit 已有雏形。
- 当前代码已通过迁移 0025-0027 补齐 crawl job、frontier attempt、host budget state 和 frontier learning event 的最小事实层。

本轮重新审查后，原 2026-05-16 阶段差距中已经补齐的项目：

- `crawl_jobs` 已作为新的 run control 表和 `/api/frontier/jobs` 控制面存在。
- `frontier_attempts` 已作为 URL 选择、执行和反馈事实存在，并记录 selected score、decision reason、host budget snapshot 和 result。
- `host_budget_states` 已承载 in-flight、allowed concurrency、status、cooldown 和 operator policy；本轮补齐后，status/cooldown 也会阻断 `run_next()`。
- stale lease reclaim 已能把 selected attempt 标为 expired，并根据 attempt snapshot 归还 host in-flight。
- topic review label 已经能进入 training snapshot、learning run、scorer version、evaluation report 和 branch yield metrics。

仍然存在的成熟化差距：

- frontier strategy 还没有成为独立可版本化、可比较的策略对象。
- host budget 的 rolling latency / yield 字段尚未接入自适应 pacing。
- topic scorer active version 尚未动态接入所有 scoring call site。
- pause/resume/recovery 已有基础 API，但还不是完整异步 worker recovery 系统。

### 4.2 AI 生成已有治理框架，但生成物仍偏脚本

当前已有基础：

- AI provider JSON 校验已经存在。
- generated workflow、trial、benchmark、capability policy 已经形成链路。
- route package 和 worker 隔离已经成为治理主路径。

主要差距：

- AI 主输出仍是模板化 Python。
- site profile、route spec、extraction spec、action plan 尚未成为一等生成物。
- capability policy 目前偏窄，还不能表达浏览器动作、结构化写入、新表创建等真实需求。
- DDL 与结构化持久化虽然有治理方向，但需要和 AI 生成脚本的保存决策更明确地接起来。

### 4.3 保存与回放已有能力，但不应主导下一阶段

当前已有基础：

- capture manifest、artifact、replay rewrite、search service 已有实现。
- 文档中已经有 WARC/WACZ、export、replay QA 等方向。

主要差距：

- replay QA 仍轻。
- full-text search、readable text、structured fields ranking 还不成熟。
- WACZ/export 还不是完整产品能力。

这些能力重要，但下一阶段应让位于 Frontier 成熟化。原因是保存和回放的质量高度依赖调度选择质量。

## 5. 八个已识别的改进方向

本轮外部项目对照后，当前已识别的优化方向应按以下八项追踪。下一阶段优先实现第 1 项和第 2 项中与 Frontier 调度成熟化直接相关的部分，其余方向保留为后续路线。

### 5.1 Frontier 状态模型与调度事实分层

把 URL 身份、topic frontier state、frontier attempt、crawl job 分开，避免把“URL 是什么”“当前 topic 下如何调度”“某次为什么被选中”“某个 crawl 批次采用什么策略”混在一起。

关键对象：

- `crawl_job`
- `frontier_attempt`
- `topic_frontier_states`
- `frontier_decision_audits`
- `frontier_leases`

### 5.2 Host budget、politeness、恢复与运行控制

把 host/domain 级预算从简单冷却升级为可学习、可恢复、可暂停/恢复的运行控制面。

关键能力：

- host/domain budget state
- adaptive cooldown
- in-flight concurrency
- stale lease reclaim
- pause / resume crawl job
- retry / revisit / retire
- trap suppression

本轮确认并实现的 5.2 运行控制范围：

- `host_budget_states.in_flight_count` 和 `allowed_concurrency` 参与 `FrontierRunner.run_next()` 调度，而不是只作为诊断字段存在。
- 本轮补齐：host budget `status` 和 `cooldown_until` 已参与 `run_next()` capacity 判断；操作员通过 `/api/frontier/host-budgets/{budget_id}/policy` 暂停 host 或设置 host budget cooldown 后，该 host 不会继续被调度。
- host capacity 是 host 级阻塞：如果最高优先级候选 host 已满，runner 会继续选择后续仍有 capacity 的 host，而不是让单个 host 阻塞整个 frontier。
- 选中 URL 并 claim lease 后增加 host in-flight；成功、失败、trial terminal outcome 后归还 in-flight。
- stale lease reclaim 不只标记 `frontier_leases` 过期，还会把关联的 selected `frontier_attempts` 标成 expired，并根据 attempt 的 host budget snapshot 归还 in-flight。
- `POST /api/frontier/host-budgets/{budget_id}/policy` 提供 operator policy 更新入口，可调整 `allowed_concurrency`、`status` 和 `cooldown_until`，用于人工 politeness / pause / recovery 控制。
- `POST /api/frontier/{frontier_id}/retry`、`/revisit`、`/retire`、`/suppress` 提供 URL/frontier state 级运行控制入口，用于恢复、立即复访、退休和 trap/manual suppression。
- adaptive cooldown 的最小实现仍由 `record_domain_success()` / `record_domain_failure()` 根据 domain success/failure budget score 计算，并同步镜像到 host budget state；更复杂的学习型 cooldown 算法保留给后续学习策略层。
- 本轮继续补齐：对照 Apache Nutch `FetchSchedule` / `AdaptiveFetchSchedule` 后，`FrontierStrategyDescriptor` 增加 `refetch_policy`，默认把 `path_heuristics.revisit_hint` 映射为 rapid / normal / slow / rare revisit interval；`FrontierRunner.run_next()` 成功路径会按该 policy 写入 `TopicFrontierState.revisit_after`，并把 `refetch_policy` 记录到 crawl job `policy_snapshot_json` 和 decision audit。当前仍不是完整 HTTP 304 / content signature changed-not-modified 自适应调度。
- 本轮继续补齐：对照 Norconex incremental crawling、YaCy crawler/search index 和当前缺失的 strategy comparison 后，`FrontierStrategyDescriptor` 增加 `evaluation_policy`，默认记录 `source=historical_frontier_attempts`、`comparison_mode=shadow-replay`、`baseline_strategy_version=single-topic-best-first-v1`、`lookback_attempts=500`、`minimum_labeled_outcomes=25`、指标集合和 `auto_activation=false`。该字段会进入 crawl job `policy_snapshot_json` 和 decision audit，用于说明 candidate strategy 应如何先在历史 attempt / decision audit 上离线比较，而不是直接 live switch。本轮进一步补齐 `FrontierRunner.evaluate_frontier_strategy_scorecard()` 和 `POST /api/frontier/strategy-scorecard`，可按 evaluation policy 汇总最近 `frontier_attempts` 的 counts、`topic_hit_rate`、`capture_success_rate`、`mean_selected_priority`、`host_budget_block_rate`、`duplicate_suppression_rate`、`discovery_hit_rate`、`mean_discovered_url_count`、`saved_information_hit_rate`、`mean_saved_record_count`、`mean_structured_field_count`、`search_index_hit_rate`、`mean_search_index_document_count`、`readable_search_index_hit_rate`、`mean_readable_search_index_document_count`、`low_noise_search_index_hit_rate`、`mean_low_noise_search_index_document_count`、`activation_blockers` 和 `eligible_for_activation`，并输出 discovery-yield metrics、saved-information yield metrics、search-index yield metrics 和 `shadow_replay` selected-only score comparison，比较 baseline 与 candidate ranking factors 在历史 selected attempts 上的分数变化。discovery-yield metrics 来自 attempt `result_json.discovered_count`，search-index yield metrics 用 attempt result 中的 `capture_kind` / `capture_id` 匹配持久 `capture_search_documents`，避免把抓取成功伪装成已发现后续 URL 或已可搜索。当前 `shadow_replay.limitations` 明确包含 `selected_attempt_only`、`no_full_candidate_set_replay` 和 `no_fetch_side_effect_replay`，因此仍不是完整 counterfactual decision replay。本轮再补一层 replay 前置证据：`run-next` decision audit 会把 `decision_json.candidate_snapshot` 保存为 `compact-frontier-candidate-snapshot-v1` 有界重放字段快照，并记录 `limit` 与 `truncated`；默认 limit 为 25，但现在纳入 `FrontierStrategyDescriptor.audit_policy`，可通过 `candidate_snapshot_limit` / `candidate_snapshot_max_limit` 控制审计体积，避免十亿级 URL 和千亿次抓取下把审计 JSON 膨胀成隐式候选队列。scorecard 现在会输出 `candidate_snapshot_replay`，用这些有界快照比较 baseline 与 candidate ranking factors 的 top candidate 是否变化，并通过 `skipped_reasons` 与 `truncated_snapshots` 说明 replay 证据缺口。若 candidate 调整了 `ranking_factors` 但 `candidate_snapshot_replay` 没有可用证据，`activation_blockers` 会包含 `candidate_snapshot_replay_evidence_missing`；若 replay 可用但有界快照被截断，`activation_blockers` 会包含 `candidate_snapshot_replay_truncated`，避免没有完整有界候选证据时直接激活会改变 live ordering 的策略。`candidate_snapshot_replay.limitations` 明确包含 `bounded_candidate_snapshot_only`、`no_full_candidate_set_replay` 和 `no_fetch_side_effect_replay`，所以它仍不是完整候选池持久化或完整 counterfactual replay。
- 本轮继续补齐：对照 Scrapy request fingerprint、Nutch URL normalizer / CrawlDb update、BUbiNG URL normalization 和 WebGraph compressed graph identity 后，runtime projection 继续保留可读 `canonical_key` 供 operator 审计；同时把 canonical key 的 SHA-256 hex digest 写入 `TopicFrontierState.duplicate_cluster_key`，并新增 `ix_topic_frontier_states_duplicate_cluster` 支持紧凑 duplicate cluster lookup。本轮进一步把 canonical frontier identity 抽到 `scheduler.url_identity`，让 sitemap frontier ingest 在创建或更新 state 时直接写入 `duplicate_cluster_key`，projection 只需要继续 backfill 旧数据。该字段是大规模 frontier 去重身份的持久索引，不是完整 duplicate cluster 明细表、compressed hyperlink graph，也不会把运行时投影升级为 durable request queue。
- 本轮继续补齐：对照 RedisBloom 的 `BF.RESERVE key error_rate capacity` / `CF.RESERVE key capacity` 和 RocksDB Bloom filter 的 `NewBloomFilterPolicy(bits_per_key)` 后，新增 `scheduler.url_identity.frontier_url_seen_filter_plan()` 与 `GET /api/frontier/seen-filter-plan`，输出 `redisbloom-rocksdb-inspired-url-seen-filter-plan-v1`。该诊断按 `expected_url_count`、`false_positive_rate` 和 `shard_count` 计算 `bits_per_key`、`hash_function_count`、总 `byte_count` / `gibibytes`、per-shard sizing 和 RedisBloom / RocksDB 配置形状；limitations 包含 `capacity_plan_only`、`not_url_seen_store`、`not_runtime_membership_check`、`false_positive_possible` 和 `not_content_seen_fingerprint`。`test_frontier_url_seen_filter_plan_sizes_probabilistic_membership_without_raw_urls` 和 `test_url_seen_filter_plan_returns_compact_capacity_diagnostic` 覆盖该容量诊断，确保十亿级 URL-seen 规划不把 raw URL list 或 runtime membership store 伪装成已实现。
- 本轮继续补齐：在 URL-seen capacity plan 之外新增 `FrontierRunner.frontier_url_seen_observation_profile()` 与 `GET /api/frontier/seen-filter-observation-profile`，输出 `redisbloom-rocksdb-inspired-url-seen-observation-profile-v1`。该 endpoint 从 bounded runtime projection 聚合 `observed_canonical_key_count`、`canonical_duplicate_url_count`、`observed_duplicate_rate`、status counts、`false_positive_budget` 和 hashed `top_duplicate_clusters`，用于把当前 canonicalization / duplicate suppression evidence 对齐到 future RedisBloom / RocksDB URL-seen filter；`top_duplicate_clusters` 只返回前 `top_duplicate_cluster_limit=10` 个 cluster，并记录 `top_duplicate_cluster_count` 与 `top_duplicate_cluster_truncated`，避免十亿级 frontier 下把 top list 当成完整 duplicate set；limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_runtime_membership_check`、`not_url_seen_store`、`false_positive_possible` 和 `raw_urls_not_returned`，避免返回 raw URL、canonical key 或把观察面伪装成 runtime membership check。
- 本轮继续补齐：对照 Apache DataSketches HLL / CPC sketch 和 Redis HyperLogLog 后，新增 `scheduler.url_identity.frontier_cardinality_sketch_plan()` 与 `GET /api/frontier/cardinality-sketch-plan`，输出 `datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1`。该诊断按 `expected_url_count`、`relative_standard_error` 和 `shard_count` 计算 approximate distinct-counting 的 `recommended_lg_k`、register count、per-shard bytes、total bytes，并列出 Apache DataSketches HLL_4 / HLL_6 / HLL_8 与 Redis HyperLogLog 配置形状；limitations 包含 `capacity_plan_only`、`not_runtime_counter`、`approximate_estimate`、`not_url_seen_store` 和 `not_deduplication_decision`，避免把 cardinality estimate 误当成 URL-seen membership、runtime counter 或 duplicate suppression。`test_frontier_cardinality_sketch_plan_sizes_distinct_counting_without_raw_urls` 和 `test_url_cardinality_sketch_plan_returns_compact_capacity_diagnostic` 覆盖该容量诊断，确保十亿级 frontier 规模估算不需要保存 raw URL list。
- 本轮继续补齐：对照 Apache Flink checkpoint / recovery 和 Kafka state update log 后，新增 `scheduler.url_identity.frontier_checkpoint_recovery_plan()` 与 `GET /api/frontier/checkpoint-recovery-plan`，输出 `flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1`。该诊断按 `expected_frontier_url_count`、`expected_state_update_rate_per_second`、`checkpoint_interval_seconds`、`recovery_replay_seconds` 和 `shard_count` 估算 checkpoint snapshot、per-checkpoint update delta 和 recovery replay tail；limitations 包含 `capacity_plan_only`、`not_runtime_checkpoint`、`not_worker_lease`、`not_exactly_once_guarantee`、`not_failure_detector` 和 `not_raw_url_store`，避免把 checkpoint plan 误当成真实 worker recovery runtime。测试：`test_frontier_checkpoint_recovery_plan_sizes_snapshot_and_replay_tail`、`test_url_checkpoint_recovery_plan_returns_compact_capacity_diagnostic`。
- 本轮继续补齐：承接 Flink checkpoint recovery plan 与 Delta CDF checkpoint/version/timestamp 边界，新增 `FrontierRunner.frontier_checkpoint_recovery_readiness_profile()` 和 `GET /api/frontier/checkpoint-recovery-readiness-profile`，输出 `flink-delta-inspired-frontier-checkpoint-recovery-readiness-profile-v1`。该 profile 只读采样 `frontier_ready_queue` hot state 和 recent `frontier_attempts` replay tail，返回 `recovery_readiness.status`、blockers、checkpoint row-key / claim-payload coverage、replay tail event-time / result-commit / frontier-state / lease coverage、`checkpoint_state_status_counts`、`replay_tail_status_counts`、bounded `checkpoint_state_profiles` 和 `replay_tail_profiles`；`checkpoint_recovery_contract.reference_model=flink_checkpoint_plus_delta_change_feed_replay_tail`。limitations 包含 `read_only_profile`、`bounded_hot_state_rows_only`、`bounded_recent_attempts_only`、`not_runtime_checkpoint`、`not_checkpoint_writer`、`not_recovery_executor`、`not_point_in_time_correct_replay`、`not_worker_lease`、`not_exactly_once_guarantee`、`not_failure_detector`、`raw_urls_not_returned`、`raw_error_text_not_returned` 和 `raw_worker_identity_not_returned`。测试：`test_frontier_checkpoint_recovery_readiness_profile_summarizes_hot_state_and_replay_tail`、`test_frontier_checkpoint_recovery_readiness_profile_reports_evidence_gaps`、`test_frontier_checkpoint_recovery_readiness_profile_rejects_invalid_inputs`、`test_frontier_checkpoint_recovery_readiness_profile_route_delegates_to_runner` 和 `test_frontier_checkpoint_recovery_readiness_profile_route_returns_validation_errors`。
- 本轮继续补齐：在 capacity plan 之外新增 `GET /api/frontier/cardinality-observation-profile` 和 `datasketches-inspired-frontier-cardinality-observation-profile-v1`。该 endpoint 从 bounded runtime frontier projection 聚合 projected URL count、observed full-domain / apex-domain / host-queue counts、status counts、topic score bucket counts、sketch candidate dimensions 和 HLL plan hint；limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_runtime_hll_counter`、`not_url_seen_store` 和 `raw_urls_not_returned`，用于把当前小样本投影对齐到后续 per-shard HLL cardinality counters，不保存 raw URL，也不创建 runtime counter。
- 本轮继续补齐：对照 WebGraph integer node id / arc stream 边界后，新增迁移 0031 和 ORM `TopicLinkEdge`，让 `record_topic_link_observation()` 在 source / target URL id 都已知时维护 `topic_link_edges` 紧凑 source -> target URL-ID 聚合，记录 `observation_count`、first/last observed、last/max topic score 和 last scorer version。原始 `topic_link_observations` 仍保存可读 URL、anchor/context、DOM region 和 score JSON；`topic_link_edges` 是后续 graph analytics 的轻量 aggregate，不是完整 compressed hyperlink graph store，也不是 live frontier queue。本轮进一步新增 `webarchiver.graph.topic_link_edges.build_topic_link_arc_stream()` 和 `GET /api/topic-review/topic-link-arc-stream`，输出 `webgraph-inspired-topic-link-arc-stream-v1` bounded compact arc stream：只包含 URL integer ids 与聚合统计，按 `(source_url_id, target_url_id)` keyset cursor 翻页，默认上限 1000、硬上限 10000，不把可读 URL、anchor 或 surrounding text 带进 graph export payload；API cursor 必须同时提供 `after_source_url_id` 和 `after_target_url_id`。
- 本轮继续补齐：scorecard 的 readable / low-noise search-index yield 会通过 `quality_yield_policy.low_noise_template_noise_ratio_max=0.25` 和 `quality_yield_policy.readable_search_index_signal=readability_signal.is_probably_readable` 暴露阈值与信号来源，避免 operator 只能看到 `low_noise_search_index_hit_rate` 却不知道低噪声定义。
- 本轮继续补齐：对照 Airbyte primary key / cursor 与 Singer `primary key` / `replication key` / `STATE` 边界后，frontier attempt 的 `saved_information_summary.record_identity_evidence.profile=airbyte-singer-inspired-saved-record-identity-v1` 会把 `record_identity` 推导出的 key-field digest、bounded identity digest count、truncation flag 和 hashed cursor evidence 写入结果证据。它只保存 digest，不保存 raw record value，不建立 entity store，也不是 deduplication decision；scorecard 新增 `saved_identity_evidence_hit_rate` 和 `mean_saved_identity_digest_count`，测试 `test_evaluate_frontier_strategy_scorecard_summarizes_saved_record_identity_evidence` 覆盖该聚合路径。
- 本轮继续补齐：generated run 的 `saved_information_summary` 现在也会从 evaluation trial results 派生 `saved_record_count`、`structured_field_count` 和同 profile 的 compact `record_identity_evidence`，来源可为 `saved_records` / `records` / `structured_fields` / `fields`。该路径让 AI 生成站点特化爬虫的 trial 结果先产出可审查的 saved-record identity evidence，再被 frontier scorecard 汇总为 saved identity 覆盖度；测试 `test_serialize_generated_script_run_includes_saved_record_identity_evidence` 覆盖不复制 raw record value 的序列化路径。
- 本轮继续补齐：`record_identity_evidence` 的多 cursor digest 路径现在输出 `cursor_value_digest_preview_limit`、`cursor_value_digest_count`、`cursor_value_digest_preview_count` 和 `cursor_value_digests_truncated`。这样 Airbyte/Singer-style incremental cursor 证据可以明确表达 digest preview 边界，避免长期运行后把 bounded cursor 样本误读为完整 state 集合；仍不复制 raw cursor value 或 raw record value。
- 本轮继续补齐：changed-ranking strategy 的 bounded snapshot replay 若只覆盖部分 decision audit，现在会以 `candidate_snapshot_replay_incomplete` 阻止 activation；`test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_has_partial_snapshot_replay` 覆盖 `candidate_snapshot_replay.status=available` 但 `skipped_decisions > 0` 的情况，避免把部分覆盖的 replay 误当成完整候选池证据。
- 本轮继续补齐：`candidate_snapshot_replay` 现在输出 `total_decisions`、`replay_coverage_rate` 和 `skipped_decision_rate`，把 bounded snapshot replay 的覆盖度与 skipped audit 占比直接带到 scorecard 响应中；`test_evaluate_frontier_strategy_scorecard_replays_bounded_candidate_snapshots` 覆盖 2 个 decision audit 中 1 个可 replay、1 个 skipped 时 `replay_coverage_rate=0.5` 且 `skipped_decision_rate=0.5`。
- 本轮继续补齐：`candidate_snapshot_replay` 现在还输出 `baseline_selected_url_change_rate`、`candidate_selected_url_change_rate`、`changed_decision_rate`、`unchanged_decision_rate` 和 `mean_top_score_delta`，把 bounded snapshot comparison 的 top URL 复现率 / candidate 改变率 / top score 平均变化从计数提升为直接可审查指标。
- 本轮继续补齐：changed-ranking strategy 的 bounded snapshot replay 即使可用、未截断且完整，若 baseline replay 无法复现原始 live selected URL，也会以 `candidate_snapshot_replay_baseline_mismatch` 阻止 activation；`test_evaluate_frontier_strategy_scorecard_blocks_activation_when_baseline_snapshot_replay_mismatches_live_selection` 覆盖该路径，避免用无法解释原始决策的 replay 证据激活会改变 live ordering 的 ranking factors。
- 本轮继续补齐：scorecard replay 当前只支持内置 `single-topic-best-first-v1` 作为 baseline；若 `evaluation_policy.baseline_strategy_version` 指向其他版本，`shadow_replay` 和 `candidate_snapshot_replay` 会返回 `status=not_applicable`、`reason=unsupported_baseline_strategy_version` 与 `supported_baseline_strategy_version=single-topic-best-first-v1`，changed-ranking activation 会被 `candidate_snapshot_replay_unsupported_baseline` 阻止，避免把默认 baseline 排序结果误报成其他 baseline version 的比较证据；`test_evaluate_frontier_strategy_scorecard_rejects_unsupported_replay_baseline_version` 覆盖该路径。
- 本轮继续补齐：当 `evaluation_policy.comparison_mode=offline-scorecard` 时，scorecard 仍输出 historical outcome metrics，但 `shadow_replay` 和 `candidate_snapshot_replay` 会返回 `status=not_applicable`、`reason=comparison_mode_not_shadow_replay`，changed-ranking activation 会被 `candidate_snapshot_replay_comparison_mode_not_shadow_replay` 阻止，避免把 offline scorecard 指标误当成可激活 changed-ranking live ordering 的 replay evidence；`test_evaluate_frontier_strategy_scorecard_blocks_changed_ranking_when_replay_mode_is_not_shadow_replay` 覆盖该路径。
- 本轮继续补齐：`candidate_snapshot_replay.skipped_reasons` 现在会把缺少非空白 live selected URL 的 audit 记为 `missing_selected_url`，即使这条 audit 带有 bounded candidate snapshot，也不会被当成可证明 baseline replay 复现真实 live decision 的 evaluated replay；`test_evaluate_frontier_strategy_scorecard_treats_missing_selected_url_as_incomplete_snapshot_replay` 和 `test_evaluate_frontier_strategy_scorecard_treats_blank_selected_url_as_incomplete_snapshot_replay` 覆盖该路径，并让 changed-ranking activation 继续通过 `candidate_snapshot_replay_incomplete` 阻止部分覆盖的 replay 证据。
- 本轮继续补齐：bounded snapshot replay 现在会把 live selected URL 不是带 host 的绝对 HTTP(S) URL 的 audit 记为 `non_fetchable_selected_url`，即使这条 audit 带有 bounded candidate snapshot，也不会被当成可证明 baseline replay 复现真实 live decision 的 evaluated replay；`test_evaluate_frontier_strategy_scorecard_treats_non_fetchable_selected_url_as_incomplete_replay` 覆盖该路径，避免 `mailto:` 等不可抓取 live selection 混入 changed-ranking activation evidence。
- 本轮继续补齐：bounded snapshot replay 现在会把 live selected URL 的非法端口这类 malformed HTTP(S) URL 同样记为 `non_fetchable_selected_url`；`test_evaluate_frontier_strategy_scorecard_treats_malformed_selected_url_as_incomplete_replay` 覆盖该路径，避免 malformed live selection 混入 changed-ranking activation evidence。
- 本轮继续补齐：bounded snapshot replay 现在只会选择带绝对 HTTP(S) URL、未 blocked 且未 suppressed 的 snapshot item；若 snapshot 里没有这样的候选，`candidate_snapshot_replay.skipped_reasons` 会记录 `no_selectable_candidate_snapshot_items`，并通过 `candidate_snapshot_replay_incomplete` 阻止 changed-ranking activation；`test_evaluate_frontier_strategy_scorecard_treats_url_less_snapshot_items_as_incomplete_replay` 覆盖缺少 URL 的快照不会被当成可比较 replay evidence，`test_evaluate_frontier_strategy_scorecard_ignores_non_fetchable_snapshot_item_urls` 覆盖 `mailto:` 等非 fetchable URL 不会参与 replay top candidate，`test_evaluate_frontier_strategy_scorecard_ignores_malformed_snapshot_item_urls` 覆盖非法端口这类 malformed HTTP(S) URL 不会参与 replay top candidate。
- 本轮继续补齐：bounded snapshot replay 判断 snapshot item status 时会先去除首尾空白并小写化，再识别 blocked / suppressed；`test_evaluate_frontier_strategy_scorecard_normalizes_candidate_snapshot_item_statuses` 覆盖 `" Blocked "` / `"SUPPRESSED"` 这类持久化边缘值，避免不可选候选被误当成可 replay evidence。
- 本轮继续补齐：bounded snapshot replay 只把 `queued` / `retry` / `revisit` 当成可选状态；`test_evaluate_frontier_strategy_scorecard_ignores_non_selectable_snapshot_statuses` 覆盖 `retired` 不会被误当成可 replay top candidate。
- 本轮继续补齐：bounded snapshot replay 会把布尔值 `eligible_by_domain=false`、历史字符串 `eligible_by_domain="false"`、数值 `eligible_by_domain=0` 和历史字符串 `eligible_by_domain="0"` 作为 domain hard gate 排除候选；`test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_ineligible_by_domain`、`test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_domain_eligibility_as_hard_gate`、`test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_domain_eligibility_as_hard_gate` 和 `test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_domain_eligibility_as_hard_gate` 覆盖旧快照里 status 仍为 queued 的 domain-ineligible item 不会参与 replay top candidate。
- 本轮继续补齐：bounded snapshot replay 会把空白 `suppression_hint` 视为缺失；`test_evaluate_frontier_strategy_scorecard_treats_blank_snapshot_suppression_hint_as_absent` 覆盖空字符串或空白字符串不会把可选候选误判成 suppressed。
- 本轮继续补齐：bounded snapshot replay 会把布尔值 `suppression_hint=false`、历史字符串 `suppression_hint="false"`、数值 `suppression_hint=0` 和历史字符串 `suppression_hint="0"` 视为缺失；`test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_suppression_hint_as_absent`、`test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_suppression_hint_as_absent`、`test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_suppression_hint_as_absent` 和 `test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_suppression_hint_as_absent` 覆盖 false / 0 不会把可选候选误判成 suppressed。
- 本轮继续补齐：bounded snapshot replay 比较 baseline / candidate top URL 与原 selected URL 前，会先去除 URL 首尾空白，再使用 frontier canonical key 比较；`test_evaluate_frontier_strategy_scorecard_normalizes_candidate_snapshot_item_urls` 覆盖边缘空白不会被误判为 top URL 改变，`test_evaluate_frontier_strategy_scorecard_compares_snapshot_urls_by_canonical_key` 覆盖大小写主机、fragment、常见 tracking query 和尾部 slash 这类已知等价 URL 不会被误报为 baseline mismatch。
- 本轮继续补齐：对照 BUbiNG 的 crawl trap resistance 后，`evaluate_path_heuristics()` 会在非搜索 URL 上把明显 query trap（参数总数过多或同一参数重复过多）短路为 `path_class=query_trap`、`suppression_hint=query-trap` 和 reason tag `query-trap`，且不会调用 page classifier；`compute_features()` 也会把同类 repeated query trap 标记为 `looks_like_trap=True`，让调度 suppression evidence 和 topic link scorer feature evidence 对齐。默认 `topic-link-rule-v1` 仍保持 `trap_penalty=0`，避免未经学习/审查改变已激活评分行为。
- 本轮继续补齐：bounded snapshot replay 会把非空 `next_eligible_at` 视为暂未释放；`test_evaluate_frontier_strategy_scorecard_ignores_snapshot_items_waiting_for_next_eligible_at` 覆盖等待中的候选不会被误当成可 replay top candidate。
- 本轮继续补齐：bounded snapshot replay 会把布尔值 `next_eligible_at=false`、历史字符串 `next_eligible_at="false"`、数值 `next_eligible_at=0` 和历史字符串 `next_eligible_at="0"` 视为缺失；`test_evaluate_frontier_strategy_scorecard_treats_false_snapshot_next_eligible_at_as_absent`、`test_evaluate_frontier_strategy_scorecard_treats_string_false_snapshot_next_eligible_at_as_absent`、`test_evaluate_frontier_strategy_scorecard_treats_numeric_zero_snapshot_next_eligible_at_as_absent` 和 `test_evaluate_frontier_strategy_scorecard_treats_string_zero_snapshot_next_eligible_at_as_absent` 覆盖 false / 0 不会把可选候选误判成等待中。
- 本轮继续补齐：bounded snapshot replay 会把 `candidate_snapshot.items` 混入非对象 entry 的 audit 记为 `malformed_candidate_snapshot_items` 并 skipped；`test_evaluate_frontier_strategy_scorecard_treats_malformed_snapshot_items_as_incomplete_replay` 覆盖这类部分损坏的 bounded snapshot 不会被当成完整 activation evidence。
- 本轮继续补齐：bounded snapshot replay 选择 top candidate 时会按 `ranking_factors` 顺序逐项比较，与 live projection ordering 对齐，而不是把所有排序因子先求和再比较；`test_evaluate_frontier_strategy_scorecard_replays_snapshot_top_candidate_with_live_factor_order` 覆盖默认 baseline 先比较 topic score 的路径，避免高 uncertainty / priority 的低 topic 候选误报为 replay top candidate。
- 本轮继续补齐：bounded snapshot replay 的 `render_hint` 只把布尔值 `should_render=true` 计为 1，非布尔 `should_render` 都计为 0，避免历史字符串或其他边缘值改变 replay 排序。
- 本轮继续补齐：bounded snapshot replay 同分打平只接受正整数 `frontier_id`，若 `frontier_id` 无效则回退到正整数 `url_id`，且浮点 ID（包括 `1.0`）不会作为正整数 ID 参与打平；`test_evaluate_frontier_strategy_scorecard_falls_back_to_snapshot_url_id_for_tiebreaker` 覆盖历史快照中空白 `frontier_id` 不会被当成 0 并错误赢过 live selected，`test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_id_tiebreakers` 覆盖 `frontier_id=1.9` 不会被截断成 1 并改变 replay 排序，`test_evaluate_frontier_strategy_scorecard_ignores_float_snapshot_id_tiebreakers` 覆盖 `frontier_id=1.0` 也不会作为正整数 ID 改变 replay 排序。
- 本轮继续补齐：bounded snapshot replay 会把布尔值数值因子视为无效数值；`test_evaluate_frontier_strategy_scorecard_ignores_boolean_snapshot_numeric_factors` 覆盖 JSON `true` / `false` 不会被当成 1 / 0 并改变 replay 排序。
- 本轮继续补齐：bounded snapshot replay 会把非整数浮点数值因子视为无效数值；`test_evaluate_frontier_strategy_scorecard_ignores_fractional_snapshot_numeric_factors` 覆盖 `1.9` 不会被截断成 1 并改变 replay 排序。
- 本轮继续补齐：`candidate_snapshot_replay.truncated_snapshots` 现在会统计任何 `candidate_snapshot.truncated=true` 或历史字符串 `candidate_snapshot.truncated="true"` 的 audit，并用 `truncated_snapshot_rate` 输出截断 audit 占 `total_decisions` 的比例；即使同一 audit 因其他原因 skipped，该计数仍会增加，便于 operator 同时看到截断和 replay coverage 两类证据缺口；`test_evaluate_frontier_strategy_scorecard_counts_truncated_snapshot_when_replay_is_skipped` 和 `test_evaluate_frontier_strategy_scorecard_counts_string_true_truncated_snapshots` 覆盖该路径。
- 本轮继续补齐 scorecard 的 yield evidence coverage counts：counts 现在包含 `discovery_evidence_attempts`、`saved_information_summary_attempts` 和 `search_index_matchable_attempts`，分别表示 attempt 是否带有 discovery yield 证据、saved-information summary 证据，以及可与 `capture_search_documents` 匹配的 capture key。本轮进一步新增 `evidence_coverage.profile=frontier-strategy-scorecard-evidence-coverage-v1`，把 discovery、saved information、search index matchable 和 search index quality evidence 的 covered / missing attempts 与 `coverage_rate` 直接暴露，并新增 `evidence_gaps` 列出 missing_attempts 大于 0 的证据缺口和 reason。这样 operator 能区分“真实零收益”和“缺少可计量证据”，避免把未写入 discovery / saved-information / search-index lineage 的 attempt 静默当成低收益。

### 5.3 Topic relevance learning loop

把 topic review label、运行收益、链接上下文和失败样本变成可版本化的学习数据，而不是只做一次性状态修改。

关键能力：

- topic review label ingestion
- uncertainty sampling
- scorer version
- training dataset snapshot
- evaluation report
- branch yield metrics
- 自动生效但可复审的 learning event

本轮 5.3 启动记录：

- 现有代码已经具备 5.3 的事件账本基线：`frontier_learning_events` 记录自动 frontier attempt success/failure，以及人工 topic review label 对 `topic_frontier_states` 的 before/after 修改。
- 现有 topic review 训练样本导出仍偏“一次性列表”：`POST /api/topic-review/training-examples/export` 会返回 label、URL 和 frontier score features，但导出动作本身没有形成可版本化快照。
- 本轮先把 5.3 收窄为无 schema 变更的最小闭环：新增 `POST /api/topic-review/training-examples/snapshot`，用 active topic scorer version（没有 active row 时回退 `topic-link-rule-v1`）或调用方传入的 `scorer_version` 生成训练集快照、轻量 evaluation report，并追加一条未审查的 `frontier_learning_events` 事件。
- 快照事件类型为 `topic_training_dataset_snapshot`，`source` 为 `evaluation`，`reviewed=false`，`scorer_version` 记录生效的 scorer 版本；`after_json.evaluation_report` 记录样本数、label 分布、按 label 聚合的平均 topic hit / uncertainty score、`feature_log_coverage_rate`、`matched_signal_counts` 和 trap feature count；`evidence_json.examples` 保留本次快照样本。
- `scripts/system/baseline_script_base.py` 记录的 topic link observation score 现在带 `scorer_version`，便于后续把链接上下文、topic score 和训练样本关联到具体评分规则版本。
- 尚未实现真正的模型训练、评估集拆分、branch yield 学习、失败样本自动重权重和 scorer 参数自动发布；这些仍保留为 5.3 后续子目标。

本轮扩大后的 5.3 v1 决策：

- 允许新增 schema，把 `topic_scorer_versions`、`topic_learning_runs`、`branch_yield_metrics` 作为一等对象，而不是继续把所有学习结果塞进 JSON 事件。
- 第一版仍采用确定性的规则学习，不引入外部 ML 框架；学习对象是 topic link scorer 的权重、阈值、source page bonus、trap/low-yield penalty 等低风险参数。
- `topic_learning_runs` 负责保存训练快照、baseline/candidate 对比评估、自动发布决策和失败原因。
- `topic_scorer_versions` 负责保存 candidate/active/rejected 等 scorer 版本状态，active scorer 应能复现并替代当前 `topic-link-rule-v1` 常量。
- `branch_yield_metrics` 先按 source URL、host 和 path signature 聚合 selected/success/failure、人工 label 命中和平均 topic score，用作 frontier priority 的有界加权项；host scope 也会继续作为 host budget pacing 的学习来源。
- 自动生效边界仅限低风险 scorer 参数和 branch yield priority 调整；新脚本、新 DDL、capability policy 扩权和 browser-first 默认策略仍必须走 trial、review 和 release 治理。
- 正式设计文档记录在 `docs/superpowers/specs/2026-05-16-topic-relevance-learning-loop-v1-design.md`。
- 本轮扩大后的实现计划记录在 `docs/superpowers/plans/2026-05-16-topic-relevance-learning-loop-v1.md`。

本轮扩大后的 5.3 v1 已实现范围：

- 新增迁移 `0028_add_topic_learning_loop_tables.py` 和 ORM 模型 `TopicScorerVersion`、`TopicLearningRun`、`BranchYieldMetric`，把 scorer 版本、学习运行和 branch yield 聚合从事件 JSON 提升为可查询的一等对象。
- topic link scorer 增加参数化入口，默认 `topic-link-rule-v1` 行为保持兼容；candidate 参数当前由确定性规则从人工 label 样本中推导，不引入外部 ML 依赖。
- `TopicLearningService.create_learning_run()` 会生成训练快照、candidate scorer、evaluation report、activation decision 和 learning events。自动激活 gate 要求最小样本数、存在 irrelevant 样本、存在正样本、存在正向通过信号，并且 candidate false positive 不比 baseline 回退；对照 River 的 online learning / drift detection 边界后，evaluation report 还会记录 `parameter_drift`，当候选 scorer 相对 base scorer 的 threshold/weight 最大改动超过阈值时，auto-activation 会以 `parameter_drift_too_large` 拒绝，要求人工复审；evaluation report 还会记录 `training_validation_split.profile=topic-learning-deterministic-holdout-v1`，按 `url_id % 5 == 0` 输出 deterministic validation holdout 的 label counts、validation metrics 和 `not_time_based_backtest` / `not_online_ab_test` 限制说明。
- 本轮继续补齐：对照 Evidently / River 的 compact monitoring 与 label-stream drift guard，新增 `FrontierRunner.topic_calibration_drift_profile()` 和 `GET /api/frontier/topic-calibration-drift-profile`，输出 `evidently-river-inspired-topic-calibration-drift-profile-v1`。该 profile 只聚合最近人工 label 与 `TopicFrontierState` 的 counts、scorer version counts、score buckets、50 分阈值 confusion/precision/recall、recent-half vs older-half drift delta 和 `drift_flags`；limitations 包含 `compact_profile_only`、`recent_labels_only`、`not_full_feature_store`、`not_time_based_backtest` 和 `raw_urls_not_returned`，因此它是 operator drift signal，不是 raw URL export 或自动激活 gate。
- 本轮继续补齐：新增 `TopicLearningService.topic_scorer_maintenance_profile()` 和 `GET /api/topic-review/scorer-maintenance-profile`，输出 `evidently-river-inspired-topic-scorer-maintenance-profile-v1`。该 profile 把 active scorer age、profiled labels since active scorer、scorer version mix、50 分阈值 calibration、recent-half drift flags 汇总成 `recommended_action`；当 recent profiled labels 足够且存在漂移信号时建议 `create_learning_run_manual_review`，并固定 `auto_activate=false`。limitations 明确包含 `does_not_create_learning_run` 和 `does_not_auto_activate_scorer`，因此它只把 stale scorer / drift 维护变成 topic-review 的只读建议，不自动创建 `TopicLearningRun`、candidate scorer 或发布 scorer。测试覆盖 `test_topic_scorer_maintenance_profile_recommends_manual_learning_run_for_recent_drift`、`test_topic_scorer_maintenance_profile_defaults_to_no_action_without_enough_labels`、`test_topic_scorer_maintenance_profile_handles_naive_datetimes`、`test_topic_scorer_maintenance_profile_counts_only_profiled_labels_since_active`、`test_active_topic_scorer_query_orders_null_activation_times_last` 和 `test_topic_review_scorer_maintenance_profile_delegates_to_topic_learning_service`。
- `POST /api/topic-review/learning-runs`、`GET /api/topic-review/learning-runs`、`GET /api/topic-review/scorer-versions`、`POST /api/topic-review/scorer-versions/{scorer_version_id}/activate` 和 `GET /api/topic-review/branch-yield-metrics` 已挂载到 topic review 控制面。
- `POST /api/topic-review/branch-yield-metrics/recompute` 已挂载到 topic review 控制面，用于手动刷新 branch yield 指标。
- branch yield 聚合会从同 scorer version 的 topic link observations 和最新人工 label 计算 source URL、host、path signature 三类 scope，记录 selected/success/failure、strong/weak/irrelevant label count、平均 topic score、`yield_score` 和 scorer version；重复重算会按 `(scope_type, scope_key, scorer_version)` 更新已有指标。
- frontier 排名已消费默认 `topic-link-rule-v1` 的 host 级和 path signature 级 branch yield，对 `priority_score` 做有界调整；同 host 下 `/post/:id`、`/search/:id` 等不同 path signature 可以得到不同排序加权，其它 scorer version 的指标不会混入当前排名。host budget pacing 仍只同步 host 级 branch yield 到 `HostBudgetState.rolling_yield_score`，避免把某个路径分支的低收益直接扩大成整站 cooldown。
- 每次学习运行、candidate 创建、自动激活、人工激活和 branch yield 更新都会追加 `frontier_learning_events`，保留未审查自动生效和人工复审证据。

本轮 5.3 仍未实现的边界：

- 本轮继续补齐：`TopicLearningService.create_learning_run()` 和 `recompute_branch_yield_metrics()` 未显式传入 scorer version 时会读取 active `TopicScorerVersion`，没有 active row 时回退 `topic-link-rule-v1`；learning run 的 candidate 参数与 baseline evaluation 会从 active scorer 的 weights/thresholds 出发，而不是只复用 active version 名称。
- 尚未实现离线模型训练、时间切分 backtest、在线 A/B、完整 concept drift detector 或人工审核 UI；当前 deterministic holdout 只提供可复现 validation evidence，不是时间回测或线上实验。
- branch yield 的重新计算目前是 service/API 层能力，尚未接入周期性 scheduler。

### 5.4 Generated Spec v1

把 AI 输出从“直接生成 Python 脚本”逐步升级为可审查、可比较、可编译的声明式 spec。

关键对象：

- site profile
- route spec
- extraction spec
- action plan
- capability policy
- Python fallback script

本轮 5.4 Generated Spec v1 MVP 启动记录：

- 新增 `src/webarchiver/ai/generated_spec.py`，把 Generated Spec v1 作为网络无关、可审查、可比较的 Pydantic schema，而不是立即接入 provider、DB、route package 或 runtime。
- `GeneratedSpecV1` 目前包含 `site_profile`、`route_spec`、`extraction_spec`、`save_policy`、`action_plan`、`capability_policy` 和可选 `python_fallback_script` 七个顶层对象。
- site profile 会规范化 domain；capability policy 会去重 requested/allowed capabilities，并在 requested capability 超出 allowed capability 时标记 blocked。
- 交叉校验要求 route 的 `extraction_target` 指向 extraction record type，action step 使用的 capability 必须已声明在 capability policy 中，`python_fallback` 策略必须附带 fallback script 元数据。
- `review_summary()` 提供面向人工审查的紧凑摘要；`comparable_dict()` 提供稳定比较 payload，并故意排除 fallback reason 这类自由文本噪声。
- 本轮没有修改 DB 模型、迁移、搜索、replay 或 DDL runtime；Generated Spec 仍不是默认主路径，但已接入一个显式 trial 切片。
- 用户已确认后续 route spec 应对齐现有 route-package matcher 形态，而不是长期保留独立 URL glob 语义。
- 本轮继续推进了一个小切片：`RouteSpecRule` 现在支持 `matcher_style: route_package` 和结构化 `matcher` payload。payload 以当前 route package 的 `route_url(url)` 约定为中心，只表达 `entrypoint: route_url`、`exact_paths` 和 `path_prefixes`，对应现有 `scripts/1/router.py` 中基于 `urlparse(url).path` 的 exact/prefix 路由判断。
- 旧 `url_patterns` 路由仍可通过默认 `matcher_style: url_patterns` 校验，用于迁移兼容；新 review summary 会列出 `route_matcher_styles`，`comparable_dict()` 会稳定保留 route-package matcher 形态并去掉空的 path rule 列表。
- 已新增 provider/prompt/validator 切片：Claude provider 可请求 `GeneratedSpecV1` JSON、校验 schema，并把 route/extraction/action 子集编译成 legacy script trial plan。
- 本轮继续补齐：对照 Outlines 的 constrained structured generation 后，`GENERATED_SPEC_PROMPT.response_schema` 不再是只约束顶层对象的松散 schema，而是直接使用 `GeneratedSpecV1.model_json_schema(mode="validation")`，让 Responses API 的 strict JSON Schema 能看到 `save_policy`、`browser_action`、`field_quality_expectations` 等嵌套结构；provider 仍保留 Pydantic 后验校验和 cross-reference 校验。
- `GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` 已能走 Generated Spec -> compiled script plan -> 现有 trial 脚本路径；该切片用于试跑兼容，不改变 runtime route package 执行链路。
- 本轮继续补齐：Generated Spec v1 的 `save_policy` 显式记录 `useful_information`、`template_noise`、`evidence_requirements` 和 `raw_capture_policy`，并进入 review summary 与 `generated_spec_save_policy` template hints，用于审查 AI 生成爬虫要保存什么、避免什么模板噪声；`useful_information` 和 `evidence_requirements` 不能为空。
- 本轮继续补齐：Generated Spec v1 的 `action_plan.steps` 可以携带显式 `browser_action`，用 `navigate` / `click` / `type` / `wait` / `scroll` / `screenshot` 描述浏览器动作、目标和 acceptance；对照 browser-use custom tools 后，`browser_action.tool_name` 可显式记录 `browser.navigate` / `browser.click` / `browser.type` / `browser.wait` / `browser.scroll` / `browser.screenshot`，若省略则编译时按 capability 派生默认工具名，若与 capability 不匹配则拒绝；对照 Stagehand 的 `observe()` / `act()` 边界后，`browser_action.observation` 可记录动作前要观察/确认的页面状态，并进入 `generated_spec_browser_action_plan`，review summary 会输出 `browser_observation_count`；browser capability step 若缺少 `browser_action` 会被拒绝，编译到 trial plan 时会进入 `generated_spec_browser_action_plan` template hints。
- 本轮继续补齐：对照 Crawl4AI 的 schema-based extraction 和 Firecrawl 的 schema-bound `extract` 后，Generated Spec v1 的 `extraction_spec` 增加 `field_quality_expectations`。每条约束必须引用已声明字段，包含字段级 `quality_expectations` 和 `evidence_selectors`，并进入 review summary、`extraction_schema` 和 `generated_spec_field_quality_expectations` template hints；未知字段引用会被拒绝，避免 AI 生成只写泛化抽取目标而缺少字段证据边界。
- 本轮继续补齐：对照 Outlines 的 constrained structured generation 后，Generated Spec trial path 的 run 列表摘要会从 `compiled_script_plan` 读取 `extraction_schema`、`generated_spec_save_policy` 和 `generated_spec_field_quality_expectations`，输出 `field_quality_summary`，让运营可以快速筛选带字段质量规则、evidence selectors 和 required evidence 计数的生成结果。对照 Stagehand / browser-use 后，run 列表摘要也会读取 `generated_spec_browser_action_plan` 并输出 `browser_action_summary`，包含 action 数、工具名、capabilities 和 observation 数，便于筛选需要浏览器动作或 observe-before-act 的生成结果。
- 本轮继续补齐：模板脚本生成会对 AI/provider 传入的 `render_label` 先做 HTML escape，再以 Python 字面量写入源码，避免引号破坏 generated script 源码，或 `<script>` 等标签注入 review / replay banner HTML。
- 本轮继续补齐：对照 Great Expectations 的 Expectation / Checkpoint 思路后，generated-script benchmark URL metadata 增加 `quality_expectations.min_non_empty_structured_fields`。trial 即使执行成功，只要 `fields` / `structured_fields` 非空字段数低于阈值，逐 URL `benchmark_expectation.quality_expectations` 会失败，并把 run acceptance 调整为 `needs_review`。
- 本轮继续补齐：对照 Airbyte / Singer 的 record-oriented connector 输出后，generated-script benchmark `quality_expectations` 增加 `min_saved_record_count`，读取 trial result 的 `saved_records` / `records` 或 `saved_information_summary.saved_record_count`。这让 AI crawler 即使成功 capture，只要没有保存足够结构化记录，也会进入 `needs_review`，避免把页面模板抓取误判为有用信息保存。
- 本轮继续补齐：对照 Mozilla Readability 的 `isProbablyReaderable()` 后，generated-script benchmark `quality_expectations` 增加 `require_probably_readable` 和 `min_readability_score`，读取 trial result 的 `readability_signal` 或 `readable_text_extraction.readability_signal`，让 successful trial 如果只抓到导航/模板文本也会进入 `needs_review`。
- 本轮继续补齐：对照 Great Expectations 的 metric suite 与 Dragnet-style useful-text signature 后，generated-script benchmark `quality_expectations` 增加 `expected_useful_text_digest`，读取 `readability_signal.useful_text_signature.digest` 或 `readable_text_extraction.readability_signal.useful_text_signature.digest`；successful trial 如果保存了模板、无关正文或缺少 compact digest，也会进入 `needs_review`。
- 本轮继续补齐：generated-script trial evaluation 会用 `include_readability_signal=True` 调用 `ArchiveService.capture_url_with_script()`，successful capture 后从响应 artifact 派生 `readable_text_extraction.readability_signal`；普通 capture API 不默认附加该派生信号，避免改变一般返回面。
- 本轮继续补齐：generated run 列表摘要新增 `benchmark_quality_summary`，从逐 URL `benchmark_expectation.quality_expectations` 聚合涉及的 quality metrics、失败 metrics、`expectation_count`、`failed_expectation_count`、`pass_rate` 和逐 metric 的 `metric_results`，便于 reviewer 快速判断 run 失败来自字段完整度、可读正文质量，还是整体/单项 quality gate 通过率不足。本轮再补齐每个 `metric_results` 的 `expected_values`、`actual_values`、`actual_count`、`missing_actual_count`、`failed_url_count`、bounded `failed_urls` 和 bounded `failed_examples`，让 reviewer 能直接看到 `min_readability_score`、`max_template_noise_ratio` 这类质量门禁的观测值分布、失败 URL 以及失败 URL 对应的 expected / actual 值，而不是只看到 metric 名称失败。`metric_results`、`metrics` 和 `failed_metrics` 现在也是 bounded preview，并输出 `metric_result_limit`、`metric_result_count`、`metric_result_total_count`、`metric_result_truncated`、`metric_limit`、`metric_count`、`metric_total_count`、`metric_truncated`、`failed_metric_limit`、`failed_metric_count`、`failed_metric_total_count` 和 `failed_metric_truncated`，`failed_count` 仍保留完整失败 metric 数，避免大规模 benchmark suite 下把 metric preview 误读为完整 quality catalog。`failed_urls` / `failed_examples` 现在还分别暴露 `failed_url_preview_limit`、`failed_url_preview_count`、`failed_url_preview_truncated`、`failed_example_preview_limit`、`failed_example_preview_count` 和 `failed_example_preview_truncated`，避免大批量 benchmark 下把前 5 条预览误读为完整失败集合。对照 Guardrails AI 后，失败 metric result 也会附加 `repair_hint.profile=guardrails-inspired-benchmark-quality-repair-v1`，把 metric 绑定到建议修复的 evidence target 和 instruction，便于后续模型重试或人工 review 使用；该 hint 不参与 scoring。`serialize_generated_script_run()` 的单次 run 详情响应也会返回同一份 `benchmark_quality_summary`，避免 operator 只能从列表摘要拿到 quality repair evidence。测试：`test_serialize_generated_script_run_marks_benchmark_quality_failed_preview_truncated`、`test_serialize_generated_script_run_bounds_benchmark_quality_metrics`。
- 本轮继续补齐：`GET /api/generated-scripts/runs` / `GeneratedScriptRunService.list_generated_script_runs()` 现在使用 `limit + 1` probe，只返回前 `limit` 条，并输出 `runs_limit`、`runs_count` 和 `runs_truncated`。这让 operator 能区分“当前只存在这些 generated run”和“这里只是最近 N 条”，避免长期运行后把 bounded run list 误读为完整生成历史。
- 本轮继续补齐：所有 generated run scorecard / profile / plan service endpoint 现在复用同一 bounded recent-run helper，使用 `limit + 1` probe 只聚合前 `limit` 条，并输出 `input_run_limit`、`input_run_count` 和 `input_run_truncated`。这让 validation outcome、saved information、browser escalation、AI call usage、repair readiness、repair plan 和 promotion readiness 的 `recent_runs_only` 限制都有机器可读边界，避免长期运行后把最近窗口聚合误读为全量健康度。
- 本轮继续补齐：对照 Great Expectations checkpoint validation 和 Guardrails validation outcome 后，generated run 列表摘要和 `serialize_generated_script_run()` 单次详情响应新增 `validation_outcome_summary.profile=great-expectations-guardrails-inspired-generated-validation-outcomes-v1`。它从逐 URL `benchmark_expectation` 聚合 validated trial count、quality/schema expectation pass/fail counts、`quality_gate_status`、failed quality metrics、failed schema fields、confidence/provenance failure counts 和 repair targets；limitations 明确包含 `summary_only`、`not_raw_validation_store`、`not_prompt_retry` 和 `not_auto_activation_decision`，因此这是 runtime-learning / reviewer evidence，不复制 raw validation payload，也不会自动重试 prompt 或激活生成爬虫。
- 本轮继续补齐：对照 whylogs 的 lightweight / mergeable data profile 边界后，新增 `GET /api/generated-scripts/validation-outcome-scorecard` 和 `validation_outcome_scorecard.profile=whylogs-inspired-generated-validation-profile-v1`。该 endpoint 从最近 generated run summaries 的 `validation_outcome_summary` 聚合 input/profiled/unprofiled run counts、trial / validated trial counts、expectation pass/fail counts、`quality_gate_status_counts`、`acceptance_status_counts`、failed quality metric profiles、failed schema field profiles 和 repair target profiles；单 run 的 `validation_outcome_summary.failed_quality_metrics` 现在是 bounded preview，并输出 `failed_quality_metric_limit`、`failed_quality_metric_count`、`failed_quality_metric_total_count` 和 `failed_quality_metric_truncated`；`validation_outcome_summary.failed_schema_fields` 现在也是 bounded preview，并输出 `failed_schema_field_limit`、`failed_schema_field_count`、`failed_schema_field_total_count` 和 `failed_schema_field_truncated`；`validation_outcome_summary.repair_targets` 现在也是 bounded preview，并输出 `repair_target_limit`、`repair_target_count`、`repair_target_total_count` 和 `repair_target_truncated`；`failed_expectation_count` 仍表示完整失败 expectation 数。`failed_quality_metric_profiles`、`failed_schema_field_profiles` 和 `repair_target_profiles` 都是 bounded 热点 preview，并会读取上游 total / truncated metadata；scorecard repair target 热点也输出 `repair_target_profile_limit`、`repair_target_profile_count`、`repair_target_profile_total_count` 和 `repair_target_profile_truncated`，避免把单 run preview 误判为完整 metric / field / repair target 集合。测试：`test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_quality_metrics`、`test_serialize_generated_script_run_summary_bounds_validation_outcome_failed_schema_fields`、`test_serialize_generated_script_run_summary_bounds_validation_outcome_repair_targets`、`test_validation_outcome_scorecard_bounds_failed_quality_metric_profiles`、`test_validation_outcome_scorecard_bounds_failed_schema_field_profiles`、`test_validation_outcome_scorecard_bounds_repair_target_profiles` 和 `test_repair_readiness_scorecard_bounds_failed_schema_field_profiles`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_script_promotion` 和 `not_drift_detector`，用于 runtime-learning review 排序，不保存 raw validation payload，也不自动重试或晋升脚本。
- 本轮继续补齐：对照 Unstructured 的 typed elements / metadata / partitioning 边界后，新增 `GET /api/generated-scripts/saved-information-scorecard` 和 `saved_information_scorecard.profile=unstructured-inspired-generated-saved-information-profile-v1`。该 endpoint 从最近 generated run summaries 的 `saved_information_summary` 聚合 input/profiled/unprofiled run counts、trial / successful trial counts、saved record / structured field counts、readability / low-noise readable counts、useful text digest counts、near-duplicate fingerprint counts、record identity evidence coverage、field profiles、failed quality metric profiles 和 failed schema field profiles；`field_profiles` 现在是 bounded 字段热点 preview，并输出 `field_profile_limit`、`field_profile_count`、`field_profile_total_count` 和 `field_profile_truncated`；`failed_quality_metric_profiles` 现在也是 bounded saved-information 质量失败热点 preview，并输出 `failed_quality_metric_profile_limit`、`failed_quality_metric_profile_count`、`failed_quality_metric_profile_total_count` 和 `failed_quality_metric_profile_truncated`；`failed_schema_field_profiles` 现在也是 bounded saved-information 字段失败热点 preview，并输出 `failed_schema_field_profile_limit`、`failed_schema_field_profile_count`、`failed_schema_field_profile_total_count` 和 `failed_schema_field_profile_truncated`，避免模型生成的高基数字段名或 metric 名把 scorecard 响应膨胀成隐式 schema / validation catalog。测试：`test_saved_information_scorecard_bounds_failed_quality_metric_profiles`、`test_saved_information_scorecard_bounds_failed_schema_field_profiles`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_text_store`、`not_element_store`、`not_entity_resolution` 和 `not_auto_script_promotion`，用于 runtime-learning review 排序，不保存 raw URL、raw text、raw record value，也不自动晋升脚本。
- 本轮继续补齐：`saved_information_summary.profile=generated-crawler-saved-information-summary-v1` 的单 run 字段列表现在也是 bounded preview，输出 `field_limit`、`field_count`、`field_total_count` 和 `field_truncated`，`fields` 只保留前 `field_limit` 个排序字段名，`structured_field_count` / `non_empty_structured_field_count` 仍表示完整计数；`failed_quality_metrics` 现在也是 bounded preview，并输出 `failed_quality_metric_limit`、`failed_quality_metric_count`、`failed_quality_metric_total_count` 和 `failed_quality_metric_truncated`，`quality_expectation_failed_count` 仍表示完整失败 expectation 数；`failed_schema_fields` 现在也是 bounded preview，并输出 `failed_schema_field_limit`、`failed_schema_field_count`、`failed_schema_field_total_count` 和 `failed_schema_field_truncated`，`schema_field_expectation_failed_count` 仍表示完整失败 expectation 数。下游 `saved_information_scorecard` 会读取这些 total / truncated 字段，避免把上游 preview 误判为完整 metric / field 集合。测试：`test_serialize_generated_script_run_summary_bounds_saved_information_fields`、`test_serialize_generated_script_run_summary_bounds_saved_information_failed_quality_metrics`、`test_serialize_generated_script_run_summary_bounds_saved_information_failed_schema_fields` 和 `test_saved_information_scorecard_bounds_failed_schema_field_profiles`。这让列表摘要和单次 run 详情不会在模型生成大量字段名、quality metric 名或 schema failure 字段名时变成隐式 schema / validation catalog。
- 本轮继续补齐：对照 Stagehand / browser-use 的 browser escalation 边界后，新增 `GET /api/generated-scripts/browser-escalation-scorecard` 和 `browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1`。该 endpoint 从最近 generated run summaries 的 `browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1` 聚合 input/profiled/unprofiled run counts、`escalation_advisory_run_count`、`current_runtime_mode_counts`、`recommended_runtime_mode_counts`、`trigger_counts`、`reason_counts`、recommended runtime mode profiles、trigger profiles 和 reason profiles；`trigger_profiles` 现在是 bounded 触发原因热点 preview，并输出 `trigger_profile_limit`、`trigger_profile_count`、`trigger_profile_total_count` 和 `trigger_profile_truncated`；`reason_profiles` 现在也是 bounded 原因热点 preview，并输出 `reason_profile_limit`、`reason_profile_count`、`reason_profile_total_count` 和 `reason_profile_truncated`，避免模型/runtime 产生的高基数 trigger 或 reason 名把 scorecard 响应膨胀成隐式 browser escalation log。测试：`test_browser_escalation_scorecard_bounds_reason_profiles`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`advisory_only`、`not_automatic_trial_rerun`、`not_runtime_browser_capability_grant`、`not_raw_validation_store` 和 `raw_urls_not_returned`，用于人工判断是否需要 selective render，不保存 raw validation payload 或 raw URL，也不自动重跑或授予浏览器能力。
- 本轮继续补齐：对照 Playwright trace 和 Stagehand observe-before-act evidence 边界后，新增 `GeneratedScriptRunService.browser_trace_readiness_profile()` 和 `GET /api/generated-scripts/browser-trace-readiness-profile`，返回 `playwright-stagehand-inspired-generated-browser-trace-readiness-profile-v1`。该 endpoint 从最近 generated run summaries 的 `browser_trace_summary` 聚合 trace coverage、traced trial coverage、action / failed-action totals、tool/action profiles 和 bounded `run_profiles`；每个 run profile 只保存 run/script id、trace readiness status、trial/action counts、failed action preview count 和 trace digest prefix，不返回 raw URL、raw target selector、raw trace、raw DOM snapshot、screenshot 或 script source。`trace_artifact_contract.source_profile=playwright-stagehand-inspired-browser-action-trace-summary-v1`，future artifact kind 是 `browser_trace_bundle_or_dom_snapshot_artifact`，但 limitations 明确 `not_playwright_trace_zip_store`、`not_dom_snapshot_store`、`not_screenshot_store`、`not_artifact_writer`、`not_functional_correctness_decision`、`not_crawler_execution` 和 `not_auto_script_promotion`。测试：`test_browser_trace_readiness_profile_aggregates_trace_evidence_without_raw_artifacts`、`test_browser_trace_readiness_profile_route_uses_bounded_limit`。
- 本轮继续补齐：对照 Guardrails validation failure repair 和 Instructor structured output retry feedback 后，新增 `GET /api/generated-scripts/repair-readiness-scorecard` 和 `repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1`。该 endpoint 从最近 generated run summaries 的 `validation_outcome_summary` 聚合 input/profiled/unprofiled run counts、needs-repair / passed run counts、`reask_candidate_count`、failed quality metric profiles、failed schema field profiles、repair target profiles、confidence failure count 和 provenance failure count；后续迭代已把 `repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1`、`runtime_failure_summary.profile=generated-crawler-runtime-failure-summary-v1` 和 saved-information near-duplicate advisory 一并纳入聚合，新增 repair attempt counts/source profiles、runtime failure profiles 与 storage-policy repair directive profiles；`failed_quality_metric_profiles` 现在是 bounded repair 热点 preview，并输出 `failed_quality_metric_profile_limit`、`failed_quality_metric_profile_count`、`failed_quality_metric_profile_total_count` 和 `failed_quality_metric_profile_truncated`；`failed_schema_field_profiles` 现在也是 bounded repair 字段热点 preview，并输出 `failed_schema_field_profile_limit`、`failed_schema_field_profile_count`、`failed_schema_field_profile_total_count` 和 `failed_schema_field_profile_truncated`；`runtime_failure_profiles` 现在也是 bounded runtime failure 热点 preview，并输出 `runtime_failure_profile_limit`、`runtime_failure_profile_count`、`runtime_failure_profile_total_count` 和 `runtime_failure_profile_truncated`；`save_policy_repair_directive_profiles` 现在也是 bounded save-policy directive 热点 preview，并输出 `save_policy_repair_directive_profile_limit`、`save_policy_repair_directive_profile_count`、`save_policy_repair_directive_profile_total_count` 和 `save_policy_repair_directive_profile_truncated`；`storage_policy_repair_directive_profiles` 现在也是 bounded storage-policy directive 热点 preview，并输出 `storage_policy_repair_directive_profile_limit`、`storage_policy_repair_directive_profile_count`、`storage_policy_repair_directive_profile_total_count` 和 `storage_policy_repair_directive_profile_truncated`；`repair_attempt_source_profiles` 现在也是 bounded repair source 热点 preview，并输出 `repair_attempt_source_profile_limit`、`repair_attempt_source_profile_count`、`repair_attempt_source_profile_total_count` 和 `repair_attempt_source_profile_truncated`，避免高基数 metric / field / runtime kind / save-policy directive / storage-policy directive / repair source 把 repair readiness 响应膨胀成隐式 validation/runtime/repair catalog。测试：`test_repair_readiness_scorecard_bounds_failed_quality_metric_profiles`、`test_repair_readiness_scorecard_bounds_failed_schema_field_profiles`、`test_repair_readiness_scorecard_bounds_runtime_failure_profiles`、`test_repair_readiness_scorecard_bounds_save_policy_repair_directive_profiles`、`test_repair_readiness_scorecard_bounds_storage_policy_repair_directive_profiles`、`test_repair_readiness_scorecard_bounds_repair_attempt_source_profiles`。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_runtime_repair_execution`、`not_auto_script_promotion` 和 `not_raw_repair_attempt_store`，用于后续 prompt repair / reask loop 排序，不保存 raw validation payload、raw repair attempt、raw completion、raw URL、raw error text 或 raw field value，也不自动执行 runtime repair 或晋升脚本。
- 本轮继续补齐：在 readiness scorecard 之后新增 `GET /api/generated-scripts/repair-plan` 和 `generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1`。该 endpoint 消费最近 run summary 的 compact `validation_outcome_summary` 和 `runtime_failure_summary`，输出 `plan_status`、`prompt_context_policy` 和排序后的 `repair_batches`；batch 按 failed quality metric、save policy、runtime failure、schema field、repair target 分组，并映射到 `tighten_content_selection`、`stabilize_runtime_timeout`、`repair_runtime_execution`、`improve_readable_content_extraction`、`repair_field_extraction` 等 instruction kind。`repair_batches` 现在是 bounded operator action preview，并输出 `repair_batch_limit`、`repair_batch_count`、`repair_batch_total_count` 和 `repair_batch_truncated`，避免 runtime / schema / target 高基数问题把 repair plan 膨胀成隐式全量任务队列。limitations 包含 `compact_plan_only`、`recent_runs_only`、`not_raw_validation_store`、`not_prompt_retry`、`not_auto_runtime_repair_execution`、`not_auto_script_promotion`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`，避免把 compact repair planning 误报成自动 runtime repair 或 raw validation/prompt store。测试：`test_generated_repair_plan_prioritizes_compact_reask_batches_without_raw_payloads`、`test_generated_repair_plan_bounds_repair_batches`、`test_generated_repair_plan_batches_runtime_failures_without_raw_payloads`、`test_list_generated_repair_plan_returns_recent_compact_plan`。
- 本轮继续补齐：对照 Great Expectations validation results 和 whylogs compact profile 后，新增 `GET /api/generated-scripts/promotion-readiness-profile` 和 `promotion_readiness_profile.profile=great-expectations-whylogs-inspired-generated-promotion-readiness-profile-v1`。该 endpoint 合并最近 run summary 的 `validation_outcome_summary` 与 `saved_information_summary`，按 script 聚合 accepted / needs-review / needs-repair runs、failed expectations、saved-information hit rate、low-noise readable rate 和 record identity evidence coverage，并输出 `promotion_status` = `review_candidate` / `needs_repair` / `insufficient_evidence` 与 blockers。`candidate_profiles` 现在是 bounded promotion review preview，并输出 `candidate_profile_limit`、`candidate_profile_count`、`candidate_profile_total_count` 和 `candidate_profile_truncated`；`script_count` 仍表示最近窗口内全量 script 聚合数量，避免生成脚本和站点规模增长后把 promotion profile 变成隐式全量 review queue。limitations 包含 `compact_profile_only`、`recent_runs_only`、`not_raw_validation_store`、`not_raw_text_store`、`not_prompt_retry`、`not_auto_script_promotion`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`，避免把 promotion review 排序误报成自动脚本晋升。测试：`test_promotion_readiness_profile_groups_recent_runs_without_raw_payloads`、`test_promotion_readiness_profile_bounds_candidate_profiles`、`test_list_promotion_readiness_profile_returns_recent_compact_profile`。
- 本轮继续补齐：`benchmark_score_summary` 也会从 benchmark_score 的 total / passed 派生 overall `pass_rate`，让 generated run 列表可以直接按总体 benchmark 通过率比较候选脚本。
- 本轮继续补齐：对照 WebArena 的 realistic web environment 和 task-level benchmark 后，generated run 列表摘要新增 `functional_correctness_summary`，从 `benchmark_score` 派生 `benchmark_task_count`、`passed_task_count`、`failed_task_count`、`task_pass_rate`、`status` 和 `reason`，让 reviewer 能直接看到 generated script version 的 functional correctness，而不用只从 `benchmark_score_summary.pass_rate` 反推。
- 本轮继续补齐：对照 Apify Platform 的 Actor run / Dataset / Key-Value Store / Request Queue 边界后，generated run 列表和详情新增 `platform_storage_summary`，用 `profile=apify-inspired-generated-run-v1` 标明 input store、default dataset / result sink、key-value-style metadata store 和 `default_request_queue.source=benchmark_dataset` 或 `inline_trial_urls`，并汇总 trial item count、successful/failed count、`capture_result_count`、`capture_kinds` 和 `benchmark_dataset_id`。这只是对现有 run evidence 的分层摘要，不是 Apify Actor runtime、webhook 或持久 request queue。
- 本轮继续补齐：对照 Diffbot 的 automatic structured extraction、字段 confidence 和 provenance 治理后，generated benchmark 的 `metadata.extraction_schema.fields` 若声明 `confidence_threshold`，scoring 会读取 trial result 的 `field_confidences`；若声明 `provenance_selector`，scoring 会读取 `field_provenance`。`schema_field_expectations` 现在会暴露 `actual_confidence`、`confidence_passed`、`actual_provenance` 和 `provenance_passed`，字段非空但低置信或证据来源不匹配时会让 benchmark 进入 `needs_review`。
- 本轮继续补齐：对照 Playwright trace viewer 和 DOM snapshot 证据后，generated benchmark 的 `quality_expectations.min_browser_trace_steps` 会读取 trial result 中 `browser_action_trace` / `browser_trace` / `trace` 的 step 数；浏览器动作 trial 若没有保留足够 trace evidence，即使 capture 成功也会进入 `needs_review`。
- 本轮继续补齐：generated run 列表和详情新增 `browser_trace_summary`，profile 为 `playwright-stagehand-inspired-browser-action-trace-summary-v1`，从 evaluation `trial_results` 中的 `browser_action_trace` / `browser_trace` / `trace`（含嵌套 result 或 `steps` 包装）抽取 compact action counts、失败 action counts、tool/action 名称、canonical action `trace_digest` 和 bounded failed action preview。`failed_actions_preview_limit`、`failed_actions_preview_count` 和 `failed_actions_preview_truncated` 会说明失败动作预览是否只是更大失败集合的前缀。该摘要明确 `raw_trace_persisted=false`、`raw_dom_snapshot_persisted=false`，limitations 包含 `not_playwright_trace_zip`、`not_dom_snapshot_store`、`not_screenshot_store` 和 `not_functional_correctness_decision`，因此它是轻量证据面，不保存原始 DOM snapshot、screenshot 或完整 Playwright trace zip。测试覆盖：`test_serialize_generated_script_run_includes_compact_browser_trace_summary_without_raw_snapshots`、`test_serialize_generated_script_run_summary_includes_compact_browser_trace_summary`、`test_serialize_generated_script_run_marks_browser_trace_failed_actions_preview_truncated`。
- 本轮继续补齐：对照 Airbyte low-code connector manifest 的 stream primary key / cursor / state 边界后，`GeneratedSpecV1.extraction_spec` 新增 `incremental_cursor_field`，必须引用已声明字段；`review_summary()` 会在存在 cursor 时输出 `record_identity.key_fields` 和 `record_identity.incremental_cursor_field`，让 reviewer 能看到生成爬虫的 record identity 和增量更新依据。
- 本轮继续补齐：对照 Airbyte 的 declarative manifest review / direct YAML editing 边界后，`POST /api/generated-scripts` 可用 JSON boolean `use_generated_spec` 显式请求 Generated Spec trial path，非 boolean 会在 workflow 前返回 `400`；`GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` 会把 provider 返回的 `comparable_spec` 持久化为 `generation_json.generated_spec_comparable`；generated run 列表和详情会输出 `generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1`，包含 `record_identity`、`workflow_graph`、route/capability 摘要、`comparable_spec_available` / `review_summary_available`，并对 canonical JSON 形式的 comparable spec 计算稳定 `manifest_hash`。这样 operator 可以通过 API 生成可比较 declarative manifest 版本，而不是只能打开完整生成脚本或全文 spec。
- 本轮继续补齐：对照 Zyte API 的 capability-oriented API surface 后，runtime capability 新增 `proxy_fetch`，Generated Spec 的 `action_plan` / `capability_policy` 可声明该能力；它在 legacy script plan 中仍映射到受控 `http_get` transport，表示 platform proxy 由运行时或 API 请求参数提供，不让生成脚本直接持有代理凭据。
- 本轮继续补齐：对照 ScrapeGraphAI 的 graph / pipeline object 后，`GeneratedSpecV1.review_summary()` 新增 `workflow_graph`，把 action plan 归纳为 `fetch_step_count`、`browser_step_count`、`extraction_step_count`、`link_step_count`、`emit_step_count` 和 `fallback_strategy`，让 reviewer 能先审查流程结构，再审查具体动作或脚本 fallback。
- route-package-native predicate 当前仍收敛为 exact/prefix path；是否扩展为更丰富但仍非 glob 的 matcher 词汇保留为后续 compiler 设计问题。
- 详细计划和后续步骤记录在 `docs/superpowers/plans/2026-05-16-generated-spec-v1-mvp.md`。

### 5.5 受控 runtime capability 与 browser escalation

把脚本和 AI spec 能使用的能力显式化，尤其是 requests-only、selective render、browser-first 之间的升级条件。

关键能力：

- `requests_fetch`
- `browser_navigate`
- `browser_click`
- `browser_type`
- `browser_wait`
- `browser_scroll`
- `extract_structured`
- `collect_links`
- `emit_capture`
- `emit_discovered_url`
- browser escalation policy

本轮 5.5 MVP 已实现范围：

- 新增 `src/webarchiver/runtime_capabilities.py`，把 runtime capability 显式化为枚举：`requests_fetch`、`browser_navigate`、`browser_click`、`browser_type`、`browser_wait`、`browser_scroll`、`extract_structured`、`collect_links`、`emit_capture`、`emit_discovered_url`。
- 新增 runtime mode：`requests_only`、`selective_render`、`browser_first`。
- 新增审计友好的 `RuntimeCapabilityDecision`，统一返回 `decision`、`allowed`、`runtime_mode`、`recommended_mode`、`requested_capabilities`、`allowed_capabilities`、`blocked_capabilities` 和 `reasons`。
- `requests_only` 允许纯 requests 抓取、结构化抽取、链接收集和 emit；遇到浏览器能力时阻断并建议 `selective_render`。
- `selective_render` 允许受控浏览器导航、等待、点击、输入、滚动以及 requests 能力，用于按需渲染页面。
- `browser_first` 作为默认高风险模式，必须带 `reviewed_browser_first=True` 才允许；该决策与 5.3 中“browser-first 默认策略仍必须走 trial、review 和 release 治理”的边界一致。
- 新增 `decide_browser_escalation()`：根据 `empty_response`、`js_required_marker`、`rendered_content_required` 建议从 requests-only 升级到 selective render；根据 `interaction_required`、`session_required` 或交互类 browser capability 建议升级到 browser-first。
- 新增 `tests/unit/test_runtime_capabilities.py` 覆盖能力枚举、requests-only 阻断、selective render 允许、browser-first grant、未知能力阻断和升级理由。
- Generated-script `capability_policy` 现在保持旧字段兼容，同时附加 `runtime_policy_version`、`runtime_capabilities`、`runtime_capability_mapping` 和 `runtime_capability_decision` evidence；默认生成脚本和 Claude provider 生成链路可直接继承该 runtime 映射。
- 用户已确认 `schema_declaration` 不算 runtime action；它现在作为 generated policy 的 `non_runtime_capabilities` evidence 保留，不进入 `runtime_capabilities` 或 runtime policy decision。

本轮关键决策：

- 本次只实现 capability policy core，不接入 DB、迁移、Generated Spec、搜索、replay 或 DDL helper。
- 新 capability 名称与 5.5 目标保持一致；用户已确认旧 `generated_policy.py` 中的 generated capability 后续应映射/迁移到新 runtime capability 词表。
- 已新增 `normalize_legacy_generated_capabilities()`，把 `http_get`、`html_parse`、`link_discovery`、`structured_extraction` 等旧能力映射到新 runtime capability，作为渐进迁移入口。
- 本轮接入生成脚本 policy evidence 时只做 additive enrichment，不改变 legacy `requested_capabilities`、`status`、`checks` 或 template metadata contract。
- 升级判定返回“建议/阻断/允许”的审计决策，不直接启动浏览器或改写 frontier 调度。

未决问题：

- browser-first 的 reviewed grant 最终应由 route package review、generated workflow release，还是单独 capability review event 提供。
- `browser_click` 在 selective render 中是否应长期允许，还是后续拆成更细的“非状态改变点击”和“状态改变交互”。

下一步：

- generated workflow 已把 generation 内的 runtime capability decision 汇总为 run-level `runtime_capability_evidence`，并随 generated run evidence 一起记录。
- 为 AI spec v1 增加 capability policy 字段时复用该模块，而不是复制 capability 字符串表。
- 把 browser escalation signal 的来源接入 requests capture / page classifier / trial benchmark，而不是由调用方手工传入。

### 5.6 AI 脚本决定保存形态与结构化 DDL 治理

落盘保存什么由 AI 生成脚本或受治理路由包决定。平台要支持脚本建立站点专用结构化表，但必须保留 DDL 门控、trial 隔离、审计和 lineage。

关键能力：

- script-owned structured tables
- DDL simulate / trial / gate
- schema 与脚本版本绑定
- row-level source metadata
- table lineage
- review / re-review event

本轮 5.6 启动记录：

- 新增 `src/webarchiver/structured_tables.py` 作为纯逻辑治理核心；本轮不执行 DDL、不新增迁移、不修改 ORM 模型。
- 结构化表声明由 `StructuredTableSpec` / `StructuredColumnSpec` 表达，绑定 `owner_script_id`、`owner_script_version` 和 `schema_version`。
- `validate_structured_table_spec()` 校验 SQL identifier、脚本归属、版本字段、重复列、平台保留 metadata 列和允许的结构化字段类型。
- `simulate_structured_table_ddl()` 只返回模拟 SQL 和 owner metadata，明确 `executes_ddl=false`；DDL 真实执行仍留给后续受治理 runtime/helper。
- 行级 lineage 的最小规范包括 source URL、capture kind/id、script id/version、table schema version、run id、ingested time 和 lineage JSON。
- `decide_ddl_gate()` 区分 simulate / trial / public：trial 只允许写入显式 trial schema；public 需要既有脚本 DDL gate 通过，并且带 `review` 或 `re_review` 事件。
- 用户已确认 public script-owned 表命名空间采用 `public` 与 promoted package schema 两条路径：active/兼容查询表可进入 `public`，package/version 绑定表优先进入 promoted package schema；不采用独立 governed schema 作为当前默认方向。
- `GovernanceService.decide_structured_table_ddl()` 已作为应用层入口接入真实 `can_enable_ddl()` 结果、placement context 和 review event evidence。
- 详细实现记录和未决问题见 `docs/superpowers/plans/2026-05-16-script-owned-structured-ddl-governance-mvp.md`。

### 5.7 Replay Interpretation / Export v2

在脚本决定保存形态的前提下，继续强化已保存证据的解释、回放、导出和质量验证能力。

关键能力：

- replay interpretation layer
- dependency index
- replay QA
- export package
- WARC / WACZ compatibility path
- content-type-aware rewrite

本轮 5.7 启动记录：

- 在不改变脚本保存形态、不新增 schema、也不修改 Generated Spec / capability / DDL / search 的前提下，先实现 replay/export v2 的最小解释核心。
- 新增 `src/webarchiver/replay/export.py`，提供 `decide_replay_rewrite()` 和 `build_dependency_index()`。
- `decide_replay_rewrite()` 以 normalized content type 为主决策 HTML / CSS / pass-through；缺失 content type 时允许从 HTML-like decoded text 做保守判断。
- 本轮继续补齐：`/api/replay/{capture_kind}/{capture_id}/resource` 已消费 `decide_replay_rewrite()` 做 content-type-aware replay dispatch；route 不再自己重复维护 HTML/CSS/pass-through 判断，缺失 content type 的 HTML-like artifact 也会走 replay rewrite。
- 本轮继续补齐：`/api/replay/{capture_kind}/{capture_id}/resource?url=...` 会用父 capture 的 `finished_at` 作为资源 lookup 时间上界，只选择同 URL 下不晚于父 capture 的最近资源 capture，并在 GET 与 POST 候选之间按 capture datetime 跨类型选最新，避免 Wayback-like replay 把旧页面和未来 CSS / image / script 混在一起，也避免较新的 POST 资源被较旧 GET 资源遮蔽。父 capture 缺少 `finished_at` 时保留现有无时间上界兼容行为。
- 本轮继续补齐：对照 ReplayWeb.page on-demand loading 和 Browsertrix / Brozzler 浏览器侧 resource fidelity 后，缺失 committed resource capture 时，`/api/replay/{capture_kind}/{capture_id}/resource?url=...` 会回退读取同 URL 且 `source_capture_kind/source_capture_id` 精确匹配父 capture 的 `PendingNetworkResponse`。committed resource capture 仍优先；pending fallback 是只读 replay 证据，不设置 `used_at`，HTML/CSS pending body 继续复用 `decide_replay_rewrite()` 与 replay rewrite helpers 并使用父 capture id 重写资源 URL。这仍不是 browser-native WARC/proxy capture、完整 replay QA runtime 或多 capture package index。
- `build_dependency_index()` 对已保存的 HTML/CSS 文本构建非持久 dependency index，记录 `dependency_index_version`、`base_url`、content-type-aware rewrite decision，以及 fetchable dependency 的 source、original、resolved URL。
- HTML dependency index 目前覆盖 `href`、`src`、`action`、`poster`、`srcset` 和 inline CSS `url(...)`；CSS dependency index 覆盖 stylesheet 中的 `url(...)`。
- 非 fetchable URL 例如 fragment、`data:`、`mailto:`、`tel:`、`javascript:`、`blob:` 和已重写的 `/api/replay/` URL 会被排除。
- 该 index 只解释已经保存的证据，不声明依赖一定已归档；后续 replay QA / export package 可以用它和 capture/artifact 清单比对 missing dependency。
- 本轮下一小步已把 dependency index 接入 `build_capture_export_package()`：调用方可从 `replay_interpretation.dependency_indexes` 获取 response HTML/CSS artifact 的非持久 index。
- 当前 export package 集成优先通过 artifact/capture 的 `content_type_code` 解析 `content_type_codes.name`，其次读取 capture response headers，最后才用 storage path 的 `.html` / `.htm` / `.css` 后缀做 fallback；读取失败会记录到 `dependency_index_failures`，不阻断 manifest、file inventory、WARC descriptor 或 replay QA。
- export package 现在同时输出 `replay_interpretation.dependency_qa`，把 dependency index 中的 resolved URL 与已归档 GET/POST capture `final_url` 精确比对，报告 checked、archived、missing 计数、缺失依赖明细、`missing_by_host` 和 `missing_by_source` 汇总。
- 本轮继续补齐：WACZ compatibility descriptor 已消费 dependency index；`portable_formats.wacz.inputs` 包含 `replay_interpretation.dependency_indexes` 和 `dependency_qa`，并暴露 `replayweb-page-service-worker-adapter` 的 embedded replay adapter descriptor，记录 browser service worker、on-demand resource loading、内部 render URL 和 external WACZ package 边界。
- 本轮继续补齐：对照 WACZ 1.1.1 规范和 OutbackCDX 后，`portable_formats.wacz.component_descriptors` 会列出 `warc_records`、`cdxj_index`、`pages_manifest`、`datapackage_manifest` 和 `datapackage_digest`；当前 WARC records 由 `portable_formats.warc.records` 提供，`cdxj_index` 会从 response WARC records 派生 `minimal-cdxj-descriptor`，目标路径为 `indexes/index.cdxj`，每条记录包含 CDXJ `line`、`urlkey`、`timestamp`、URL、mime、status、digest、length、filename、source artifact id 和 `source_artifact_storage_path`；`filename` 指向 WACZ 包内 WARC 路径（例如 `archive/capture-get-7.warc`），内部 artifact storage key 只作为 lineage 留在 `source_artifact_storage_path`；实际 `.wacz` 中的 `indexes/index.cdxj` 会在 WARC bytes 生成后写入 response WARC record `offset`，并把 `length` 写成该 WARC record 的 byte length，同一条 CDXJ 的 `digest` 会复用实际 WARC record 的 `WARC-Payload-Digest`（导出 payload bytes 的 sha256），普通 export-package descriptor 不伪造尚未生成的 byte locator 或改写 digest；`pages_manifest` 会生成 `minimal-wacz-pages-jsonl-descriptor`，目标路径为 `pages/pages.jsonl`，记录 JSONL `line`、URL、RFC3339 `ts`、title、source capture 和 replay URL；title 会优先来自 `search.readable_text_extraction` 的 `derived_metadata.document_title`，其次来自 `derived_metadata.leading_heading`，缺失时为空字符串；只有缺少 capture URL 时才保留 `pages_jsonl_not_generated`；`datapackage_manifest` 会生成 `minimal-wacz-datapackage-descriptor`，并在实际 `.wacz` 的 `datapackage.json` 与 descriptor 中记录 `wacz_version = "1.1.1"` 和 WACZ contextual metadata（`created`、`modified`、`software`、`mainPageUrl`、`mainPageDate`）；`datapackage_digest` 会生成 `minimal-wacz-datapackage-digest-descriptor` 和 `datapackage-digest.json`；`portable_formats.wacz.status=package_endpoint_ready` 并暴露 `/api/captures/{capture_kind}/{capture_id}/export.wacz`。
- 本轮继续补齐：WARC `WARC-Date`、CDXJ `timestamp`、`pages/pages.jsonl` 的 `ts` 和 datapackage contextual timestamps 都使用 capture timestamp，优先 `finished_at`，缺失时回退到 `started_at`，避免外部 WACZ package 的索引时间漂到导出时刻。
- 本轮继续补齐：新增 `build_capture_wacz()` 和 `GET /api/captures/{capture_kind}/{capture_id}/export.wacz`，生成单 capture WACZ zip，包含 `archive/capture-{kind}-{id}.warc`、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json`；这不是多 capture package index 或完整浏览器 replay QA runtime。
- 本轮继续补齐：对照 py-wacz / WACZ validation 边界后，新增 `capture_wacz_integrity_profile()` 和 `GET /api/captures/{capture_kind}/{capture_id}/wacz-integrity-profile`，返回 `py-wacz-inspired-wacz-integrity-profile-v1`。该 profile 会检查 required components、`datapackage_resource_hash_checked_count`、`datapackage.json` resource hashes、`datapackage-digest.json`、CDXJ record count、pages record count、WARC record locator count 和 WARC payload digest count；limitations 包含 `compact_profile_only`、`not_full_wacz_schema_validation`、`not_replay_runtime_validation`、`not_access_control_decision` 和 `payload_bytes_not_returned`，因此它是 compact integrity/readiness profile，不返回 payload bytes，也不替代完整 WACZ schema validator 或实际 replay runtime validation。
- 本轮继续补齐：对照 WACZ package 结构后，新增 `capture_wacz_package_index_plan()` 和 `GET /api/captures/wacz-package-index-plan`，返回 `wacz-multi-capture-package-index-plan-v1`。该容量诊断用 `package_model=multi_capture_wacz_archive_plus_cdxj_pages_datapackage` 估算 package-level multi-capture 的 `archive_files.warc_file_count`、`indexes/index.cdxj` CDXJ total/per-shard sizing、`pages/pages.jsonl` sizing、`datapackage_manifest.resource_count` 和 `datapackage-digest.json`；limitations 包含 `capacity_plan_only`、`not_multi_capture_wacz_builder`、`not_global_cdx_server`、`not_zip64_validation` 和 `not_access_control_decision`，因此它只是多 capture WACZ index 形状和容量证据，不替代实际 builder、OutbackCDX/pywb CDX service 或 access policy。
- 本轮继续补齐：对照 pywb CDX lookup、OutbackCDX partitioned CDX 服务和 WACZ package-level `indexes/index.cdxj` 后，新增 `capture_wacz_cdxj_shard_index_plan()` 和 `GET /api/captures/wacz-cdxj-shard-index-plan`，返回 `pywb-outbackcdx-inspired-wacz-cdxj-shard-index-plan-v1`。该容量诊断把 multi-capture CDXJ rows 规划为 `surt_urlkey_hash_prefix` shard + `urlkey_plus_capture_timestamp_desc` sort key，估算 total/per-shard CDXJ bytes、optional latest-pointer rows/bytes，并用 `lookup_boundaries` 明确 TimeGate nearest timestamp、TimeMap range scan、latest pointer、WACZ build 后 CDXJ record offset 和 bounded query fanout。limitations 包含 `capacity_plan_only`、`not_runtime_cdx_server`、`not_outbackcdx_cluster`、`not_wacz_builder`、`not_warc_record_locator_source_of_truth`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`，因此它只是 replay lookup shard sizing，不是 pywb/OutbackCDX runtime、WACZ builder、WARC locator 真相源或访问控制。测试：`test_capture_wacz_cdxj_shard_index_plan_sizes_replay_lookup_metadata`、`test_capture_wacz_cdxj_shard_index_plan_rejects_invalid_inputs` 和 `test_wacz_cdxj_shard_index_plan_route_returns_capacity_descriptor`。
- 本轮继续补齐：对照 BagIt / RFC 8493 的 payload manifest 与 tag manifest fixity boundary 后，新增 `capture_wacz_multi_capture_build_manifest_plan()` 和 `GET /api/captures/wacz-multi-capture-build-manifest-plan`，返回 `bagit-wacz-inspired-multi-capture-build-manifest-plan-v1`。该 metadata-only plan 从最近 GET / POST response capture metadata 生成 bounded capture window，按 `captures_per_warc_file` 分配 `archive_part_id`，声明 `archive_files.path_template=archive/capture-window-{window_id}-part-{part_id}.warc.gz`、`cdxj_index.path=indexes/index.cdxj`、`pages_manifest.path=pages/pages.jsonl`，并在 `component_manifest.profile=bagit-inspired-wacz-component-manifest-v1` 中记录 `manifest_algorithm=sha256`、`payload_manifest=manifest-sha256.txt`、`tag_manifest=tagmanifest-sha256.txt` 和 WACZ 组件资源清单；后续补充 `max_warc_file_payload_bytes` query 参数，用 artifact `size_bytes` 做 byte-aware WARC part planning，并在响应中暴露 `archive_files.partition_policy=capture_count_or_estimated_payload_bytes`、`archive_files.max_warc_file_payload_bytes` 和 `archive_part_profiles.estimated_payload_bytes`，让 operator 在实际 builder 读取 payload 前发现 oversized planned parts；limitations 包含 `metadata_only`、`payload_bytes_not_read`、`estimated_payload_bytes_only`、`not_multi_capture_wacz_builder`、`not_zip64_validation`、`not_replay_runtime_validation`、`not_access_control_decision`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`，因此它不是多 capture WACZ builder、ZIP64 validator、replay runtime validation 或 access-control decision。
- 本轮继续补齐：新增 `GET /api/captures/{capture_kind}/{capture_id}/dependency-index`，可直接查看 capture 的 dependency indexes、read failures 和 dependency QA，不需要拉取完整 export package。
- 本轮继续补齐：对照 warcio 后，`portable_formats.warc.writer` 记录 `webarchiver-built-in-stream-warc-writer`、stream record 输出、`sha256` digest、artifact storage payload source 和 `/export.warc` endpoint，避免 WARC descriptor 只描述 records 而缺少 writer 证据；writer descriptor 还通过 `warcinfo_record`、`http_message_blocks`、`archive_proxy_capture` 和 `extension_headers` 声明实际 stream 会生成 `warcinfo`、request/response HTTP message block、archive proxy 捕获边界以及 WebArchiver extension headers。对照 Brozzler / warcprox 后，`archive_proxy_capture` 当前显式记录 `status=not_configured`、`archive_proxy=not_configured`、`captures_browser_network=false`、`source=persisted_capture_artifacts`、`reason=warcprox_not_configured`，避免把基于已保存 artifact 的 WARC export 误写成浏览器网络代理捕获。
- 本轮继续补齐：实际 WARC record 的 `WARC-Payload-Digest` 会按导出时读取到的 payload bytes 重新计算 sha256，而不是盲信 manifest 中的 artifact hash；artifact hash 仍作为内部 lineage evidence 保留。
- 本轮继续补齐：对照 WARC revisit records 后，新增 `capture_payload_dedupe_plan()` 和 `GET /api/captures/payload-dedupe-plan`，返回 `warc-revisit-content-addressed-payload-dedupe-plan-v1`。该诊断用 `dedupe_model=payload_digest_index_plus_warc_revisit_records` 估算千亿级 capture 的 raw / unique / deduplicated payload bytes、sha256 digest index 和 per-shard sizing，并在 `revisit_record_plan` 中明确 `WARC-Type: revisit`、`WARC-Refers-To`、`WARC-Refers-To-Target-URI`、`WARC-Refers-To-Date` 与 `WARC-Payload-Digest` 映射。limitations 包含 `capacity_plan_only`、`not_runtime_deduplication_store`、`not_payload_byte_compare`、`not_access_control_decision` 和 `not_payload_integrity_verification`，因此它不建立 runtime dedupe store、payload byte compare、search dedupe 或 replay selection。
- 本轮继续补齐：新增 `capture_warc_revisit_savings_plan()` 和 `GET /api/captures/warc-revisit-savings-plan`，返回 `warcio-warc-revisit-storage-savings-plan-v1`。该诊断在 payload dedupe plan 之外显式估算 WARC revisit record overhead、gross saved payload bytes、`net_payload_pebibytes_saved` 和 per-shard revisit record sizing；`export_boundaries.payload_validation=export_recomputes_WARC-Payload-Digest_before_revisit_record`，reference evidence 缺失时回退普通 response record。limitations 包含 `capacity_plan_only`、`not_runtime_deduplication_store`、`not_payload_byte_compare`、`not_warc_writer`、`not_wacz_builder`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。测试：`test_capture_warc_revisit_savings_plan_estimates_record_overhead_and_net_storage_saved`、`test_capture_warc_revisit_savings_plan_rejects_invalid_inputs`、`test_warc_revisit_savings_plan_route_returns_capacity_descriptor` 和 `test_warc_revisit_savings_plan_route_rejects_invalid_inputs`。
- 本轮继续补齐：对照 warcio record offsets、OutbackCDX locator metadata 和 WACZ CDXJ record offset 边界后，新增 `capture_warc_segment_index_plan()` 和 `GET /api/captures/warc-segment-index-plan`，返回 `warcio-outbackcdx-inspired-warc-segment-index-plan-v1`。该容量诊断用 `index_model=warc_segment_file_plus_record_locator_index` 估算 `estimated_warc_record_count`、`estimated_warc_segment_count`、`estimated_locator_index_bytes`、per-shard locator rows/bytes，sharding 使用 `warc_segment_id_hash_prefix`，lookup boundary 是 `cdxj_urlkey_timestamp_points_to_warc_segment_locator`。limitations 包含 `capacity_plan_only`、`not_warc_writer`、`not_wacz_builder`、`not_runtime_cdx_server`、`not_warc_record_locator_source_of_truth`、`not_payload_byte_reader`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。测试：`test_capture_warc_segment_index_plan_sizes_record_locator_metadata`、`test_capture_warc_segment_index_plan_rejects_invalid_inputs`、`test_warc_segment_index_plan_route_returns_capacity_descriptor` 和 `test_warc_segment_index_plan_route_rejects_invalid_inputs`。
- 本轮继续补齐：对照 BagIt manifest / tagmanifest 和 warcio payload digest verification 边界后，新增 `capture_payload_fixity_sample_plan()` 和 `GET /api/captures/payload-fixity-sample-plan`，返回 `bagit-warcio-inspired-payload-fixity-sample-plan-v1`。该诊断用 `fixity_model=bounded_sampled_payload_reads_plus_compact_digest_manifest` 估算十亿级 payload objects 下每日 sampled payload reads、rolling rescan reads、`estimated_daily_fixity_object_count`、compact manifest bytes 和 per-shard sizing；manifest row 只保存 digest / artifact id / content bucket / fixity status，不保存 raw URL、payload 或 artifact path。limitations 包含 `capacity_plan_only`、`not_runtime_fixity_verifier`、`not_storage_inventory_reader`、`not_warc_writer`、`not_wacz_builder`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。测试：`test_capture_payload_fixity_sample_plan_sizes_bounded_payload_reads`、`test_capture_payload_fixity_sample_plan_rejects_invalid_inputs` 和 `test_payload_fixity_sample_plan_route_returns_capacity_descriptor`。
- 后续补齐：新增 `artifact_storage_payload_fixity_sample_profile()` 和 `GET /api/captures/payload-fixity-sample-profile`，返回 `bagit-warcio-inspired-payload-fixity-sample-profile-v1`。该 profile 把 capacity plan 落到 active GET / POST artifact metadata 上，使用 deterministic daily sample + rolling rescan window 选择 bounded `sample_rows`；row 只暴露 artifact kind、payload digest prefix、content length/type bucket、storage backend、score bucket、sample reasons 和 `fixity_status=selected_for_future_payload_read`，不读取 payload、不调用 storage listing、不返回 raw URL、artifact path 或完整 storage key。测试：`test_artifact_storage_payload_fixity_sample_profile_selects_bounded_metadata_only_rows`、`test_artifact_storage_payload_fixity_sample_profile_rejects_invalid_inputs_without_querying`、`test_payload_fixity_sample_profile_route_delegates_to_lifecycle_service` 和 `test_payload_fixity_sample_profile_route_rejects_invalid_inputs`。
- 本轮继续补齐：新增 `capture_payload_digest_index_key()` 和 `GET /api/captures/payload-digest-index-key`，返回 `warc-revisit-payload-digest-index-key-v1`，把单个 `WARC-Payload-Digest` 规范化为 sha256 digest index key evidence，包含 `digest_prefix`、`shard_id`、power-of-two `content_length_bucket`、`content_type_bucket`、`index_key`、`raw_url_persisted=false` 和 `payload_persisted=false`。limitations 包含 `diagnostic_index_key_only`、`not_runtime_lookup`、`not_payload_integrity_verification` 和 `not_access_control_decision`，因此它只是 future digest index key contract，不执行运行时 lookup、payload 校验或 access policy。
- 本轮继续补齐：新增 `capture_payload_reuse_observation_profile()` 和 `GET /api/captures/payload-reuse-observation-profile`，返回 `warc-revisit-payload-reuse-observation-profile-v1`。该 profile 从 bounded `get_artifacts` / `post_artifacts` content hash sample 聚合 duplicate payload digest groups，输出 artifact/digest counts、observed payload bytes、dedupe candidate bytes、duplicate artifact/byte rates 和 bounded `top_duplicate_payloads`；top duplicate 只返回 digest prefix、artifact count、content length、content type code 和 dedupe candidate bytes，不返回 raw URL、artifact path、完整 digest 或 payload bytes。`top_duplicate_payload_limit`、`top_duplicate_payload_count` 和 `top_duplicate_payload_truncated` 会说明 top list 是否截断，避免把 bounded hotspot list 误读为完整重复集合。limitations 包含 `compact_profile_only`、`bounded_artifact_sample_only`、`digest_match_only`、`not_payload_byte_compare`、`not_runtime_deduplication_decision`、`not_runtime_deduplication_store`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，因此它是 WARC revisit / payload dedupe 的 operator observation surface，不是 runtime dedupe store。测试：`test_capture_payload_reuse_observation_profile_summarizes_digest_clusters_without_raw_paths`、`test_capture_payload_reuse_observation_profile_marks_top_duplicates_truncated`、`test_payload_reuse_observation_profile_route_returns_compact_profile`。
- 本轮继续补齐：新增 `capture_revisit_candidate_profile()` 和 `GET /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile`，返回 `warc-revisit-candidate-profile-v1`。该 profile 对单个 capture 的 response artifact digest 做 bounded 既有 capture match，输出 digest、content length、content type code、reference capture ids、`matching_payload_count` 和 `warc_revisit_record` 候选映射；limitations 包含 `digest_match_only`、`not_payload_byte_compare`、`not_runtime_deduplication_decision`、`not_runtime_deduplication_store`、`raw_url_not_returned` 和 `payload_bytes_not_returned`，因此它只提供 WARC revisit 候选证据，不返回 URL / storage path / payload，也不建立 runtime dedupe store。
- 本轮继续补齐：新增持久 `capture_payload_digest_index` 和 `src/webarchiver/application/payload_digest_index.py`。成功 capture 经 `ArchiveService.capture_url()`、`ArchiveService.capture_url_with_script()` 或 frontier 成功 attempt 完成路径后，会 best-effort upsert compact digest row：normalized sha256 payload digest、16 hex digest prefix、shard、content length、length bucket、content type code、capture kind/id、response artifact id 和 capture time。写入使用 nested transaction/savepoint，索引异常不会污染外层 capture/frontier 事务。`revisit-candidate-profile` 现在优先读该索引，命中时 `source=capture_payload_digest_index` 且 limitations 包含 `persisted_payload_digest_index_metadata_only`；索引不可用时 rollback 后回退旧 artifact scan，并标出 `payload_digest_index_unavailable` / `artifact_table_scan_fallback`。该索引不保存 raw URL、artifact storage path 或 payload bytes；它是运行期 digest-match evidence，但仍有 `not_runtime_deduplication_store` 边界，不是 payload byte compare、access-control decision、replay selection 或最终 content-addressed blob store。
- 本轮继续补齐：新增 `capture_payload_digest_index_observation_profile()` 和 `GET /api/captures/payload-digest-index-observation-profile`，返回 `warc-revisit-payload-digest-index-observation-profile-v1`。该 profile 从最近 `capture_payload_digest_index` rows 做 bounded metadata-only observation，输出 input / usable / malformed index row count、distinct payload digest count、duplicate payload digest count、duplicate index row count、`observed_duplicate_index_row_rate`、bounded `top_duplicate_payloads`、`top_shards` 和 `content_length_buckets`；top duplicate 只返回 digest prefix、index row count、content length、content type code 和 dedupe candidate bytes。limitations 包含 `bounded_payload_digest_index_sample_only`、`index_metadata_only`、`not_payload_byte_compare`、`not_runtime_deduplication_decision`、`not_runtime_deduplication_store`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，因此它是 WARC revisit / payload digest index 的 operator observation surface，不是 payload byte compare、GC、删除计划或 replay selection。测试：`test_capture_payload_digest_index_observation_profile_summarizes_index_metadata_only`、`test_capture_payload_digest_index_observation_profile_rejects_invalid_limit`、`test_payload_digest_index_observation_profile_route_returns_compact_profile`。
- 本轮继续补齐：新增 `capture_content_seen_observation_profile()` 和 `GET /api/captures/content-seen-observation-profile`，返回 `mercator-warc-revisit-inspired-content-seen-observation-profile-v1`。该 profile 从最近 `capture_payload_digest_index` rows 做 bounded metadata-only content-seen observation，输出 input / usable / malformed index row count、distinct content digest count、reusable content digest count、reusable content seen row count、observed payload bytes、content seen reuse rate、bounded `top_content_seen_digests`、`top_shards` 和 `content_type_code_counts`。top digest 只返回 payload digest prefix、content seen count、capture kind counts、content length min/max、content type code、shard ids 和 `content_seen_status=reusable_payload_digest`，不返回 raw URL、artifact path 或 payload bytes。`content_seen_boundaries` 明确 `content_seen_key=sha256_payload_digest_plus_content_length`、`url_seen_boundary=separate_canonical_url_seen_filter_or_store`、`warc_revisit_reference=identical_payload_digest_revisit_candidate_evidence` 和 `payload_byte_compare_required_before_runtime_deduplication=true`。limitations 包含 `content_seen_observation_only`、`not_url_seen_store`、`not_runtime_content_seen_store`、`not_payload_byte_compare`、`not_runtime_deduplication_decision`、`not_warc_revisit_decision`、`raw_url_not_returned`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，因此它只把 Mercator content-seen 边界落成 observation surface，不创建 runtime content-seen store、payload verifier、dedupe decision 或 WARC revisit decision。测试：`test_capture_content_seen_observation_profile_summarizes_digest_reuse_without_raw_urls`、`test_capture_content_seen_observation_profile_rejects_invalid_limit`、`test_content_seen_observation_profile_route_returns_compact_profile`。
- 本轮继续补齐：新增 `capture_http_validator_coverage_profile()` 和 `GET /api/captures/http-validator-coverage-profile`，返回 `norconex-nutch-inspired-capture-http-validator-coverage-profile-v1`。该 profile 从 bounded recent GET/POST captures 的 `response_headers_json` 和 response artifact digest metadata 统计 ETag、Last-Modified、Cache-Control、HTTP 304/not-modified、payload digest、status bucket 和 readiness counts；bounded `capture_profiles` 只返回 capture kind/id、captured time、status bucket、content type code、validator booleans、payload digest prefix 和 `validator_readiness_status`，不返回 raw URL、raw header values、artifact path 或 payload bytes。`validator_contract` 明确 future conditional request headers 是 `If-None-Match` / `If-Modified-Since`，validator sources 是 `response_headers_json.etag` / `response_headers_json.last-modified`，content change signal 是 `payload_digest_or_http_304_not_modified`。limitations 包含 `bounded_recent_captures_only`、`not_conditional_fetch_runtime`、`not_http_validator_store`、`not_adaptive_fetchschedule_runtime`、`not_ready_queue_mutation`、`not_frontier_claim`、`not_content_change_detector`、`raw_header_values_not_returned` 和 `payload_bytes_not_read`，因此它只把 Norconex/Nutch incremental refetch evidence 落成 observation surface，不执行 conditional request、HTTP validator store、content changed/not-modified 判定或 scheduler mutation。测试：`test_capture_http_validator_coverage_profile_summarizes_validators_without_raw_values`、`test_capture_http_validator_coverage_profile_rejects_invalid_limit`、`test_http_validator_coverage_profile_route_returns_compact_profile`。
- 本轮继续补齐：把已有 artifact content-addressed 保存语义抽成 `shared_storage.content_addressed_artifact_key()` 和共享 `_store_content_addressed_artifact()`。`store_get_artifact()` 与 `store_post_artifact()` 现在共用同一保存路径：先按 sha256 + size 查未删除 artifact row，命中时直接复用且不写对象存储；缺失时才写 `get-artifacts/{digest_prefix}/{digest}.html|.bin` 或 `post-artifacts/{digest_prefix}/{digest}.bin`。这把基础 runtime payload blob 去重从分散实现提升为可测试契约；剩余缺口转为引用计数 GC、跨 backend object-lock policy、payload byte compare 和更完整生命周期控制，而不是“完全没有 content-addressed artifact 保存”。
- 本轮继续补齐：新增 `artifact_storage_reference_profile()`，输出 `content-addressed-artifact-reference-profile-v1`。该 profile 按 storage key 聚合 active GET/POST artifact reference count、distinct key count、multi-reference key count 和 bounded top referenced keys；soft-deleted rows 不计入 active references。它给 `storage-audit --delete` 前的人工检查提供 metadata-only evidence，帮助识别同一 content-addressed payload 被多个 capture 复用的情况；仍不读取 payload bytes，不做自动引用计数 GC、保留期策略或 object-lock policy。
- 本轮继续补齐：把同一个 reference profile 暴露到 `GET /api/captures/artifact-storage-reference-profile`。HTTP 入口复用 `artifact_storage_reference_profile()`，返回同一 `content-addressed-artifact-reference-profile-v1` 形状，便于 operator UI 或后台维护面在删除前查看 active reference count / multi-reference key count；route 只读，不读取 payload bytes，也不执行删除。
- 本轮继续补齐：新增 `artifact_storage_deletion_plan()` 和 `storage-audit --deletion-plan`，输出 `content-addressed-artifact-deletion-plan-v1` dry-run。该 plan 复用 storage key 列表与未删除 artifact row 对比，列出 `candidate_delete_keys` 和 `blocked_referenced_keys`，但不会调用 backend delete；它是删除前审批 evidence，不是 retention policy、object-lock verification 或自动引用计数 GC。
- 本轮继续补齐：把同一个 deletion plan 暴露到 `GET /api/captures/artifact-storage-deletion-plan`。HTTP 入口复用 `artifact_storage_deletion_plan()`，接受 `prefix` / `limit`，返回同一 `content-addressed-artifact-deletion-plan-v1` dry-run 形状；route 只读，不读取 payload bytes，也不执行删除。
- 本轮继续补齐：`artifact_storage_deletion_plan()`、`storage-audit --deletion-plan`、`storage-audit --delete` 和 HTTP deletion-plan 现在支持 `min_age_seconds`。该门槛使用 artifact `created_at` 作为保守 retention evidence；年龄不足或缺少 `created_at` evidence 的 orphan key 会进入 `blocked_retention_keys`，不会进入 candidate/delete keys。这仍不是完整 retention policy 或 object-lock verification，但能降低对象存储 listing / DB 事务可见性延迟导致的误删风险。
- 本轮继续补齐：deletion plan 现在生成 deterministic `plan_id`、`plan_digest` 和 `plan_fingerprint`。摘要输入包含候选删除 key、引用阻断 key、保留期阻断 key、prefix、limit、truncated 和 `min_age_seconds`，用于后续审批 ledger 或人工流程复核同一候选集合；plan id 仍不等于授权删除凭证。
- 本轮继续补齐：普通 deletion plan 的 `candidate_delete_keys`、`blocked_referenced_keys` 和可选 `blocked_retention_keys` 现在都显式暴露 preview boundary：`candidate_delete_key_limit` / `candidate_delete_key_count` / `candidate_delete_key_truncated`、`blocked_referenced_key_limit` / `blocked_referenced_key_count` / `blocked_referenced_key_truncated`、`blocked_retention_key_limit` / `blocked_retention_key_count` / `blocked_retention_key_truncated`。这避免十亿级对象桶下把有界审批预览误读为完整 bucket 清单；审批/删除门禁仍以 `plan_digest` 和 `plan_fingerprint` 为准。测试：`test_artifact_storage_deletion_plan_marks_bounded_key_lists_truncated`。
- 本轮继续补齐：`cleanup_orphan_artifacts()` 的显式删除输出也暴露 bounded batch metadata。`deleted_keys` 现在配套 `deleted_key_limit` / `deleted_key_count` / `deleted_key_truncated`；启用 `min_age_seconds` 时返回的 `blocked_retention_keys` 也配套 `blocked_retention_key_limit` / `blocked_retention_key_count` / `blocked_retention_key_truncated`。这避免 operator 把一次 `limit` 批量删除结果误读为完整 orphan/delete 集合。测试：`test_cleanup_orphan_artifacts_marks_bounded_delete_and_retention_lists_truncated`。
- 本轮继续补齐：`cleanup_orphan_artifacts_for_deletion_plan_page()` 返回的 `content-addressed-artifact-deletion-plan-page-delete-v1` 也暴露 `deleted_key_limit` / `deleted_key_count` / `deleted_key_truncated`。这里的 limit 来自 `page_limit`；`has_more=true` 表示后续 storage page 存在，不表示当前页 `deleted_keys` 被隐藏截断。测试：`test_cleanup_orphan_artifacts_for_deletion_plan_page_recomputes_page_and_deletes_only_matching_candidates`。
- 本轮继续补齐：`artifact_storage_deletion_plan_page()` 返回的 `content-addressed-artifact-deletion-plan-page-v1` 现在也为 `candidate_delete_keys`、`blocked_referenced_keys` 和可选 `blocked_retention_keys` 暴露同一组 key-list boundary metadata。page plan 的 limit 来自 `page_limit`，各 `*_key_truncated=false` 表示当前页列表完整；跨页存在性仍由 `has_more` / 顶层 `truncated` 表达。测试：`test_artifact_storage_deletion_plan_page_uses_paged_storage_and_candidate_reference_lookup`、`test_artifact_storage_deletion_plan_page_marks_retention_key_list_page_scoped`。
- 本轮继续补齐：普通 `audit_artifact_storage()` / `storage-audit` 输出的 `orphan_keys` 现在显式暴露 `orphan_key_limit` / `orphan_key_count` / `orphan_key_truncated`。这让最基础的对象桶审计也能说明 orphan key preview 的边界，避免十亿级对象桶下把 bounded sample 误读为完整 orphan 清单。测试：`test_audit_artifact_storage_reports_unreferenced_storage_keys`、`test_audit_artifact_storage_applies_prefix_and_output_limit`。
- 本轮继续补齐：新增 `artifact_storage_deletion_approvals`、`approve_artifact_storage_deletion_plan()` 和 CLI `storage-audit --approve-plan`，形成最小 approval metadata ledger。CLI 会读取 deletion-plan JSON，把 plan id/digest/fingerprint、decision、approved_by、备注和候选/阻断计数写入表；它不保存完整 candidate key list，不读取 payload bytes，也不执行删除，只是把人工 decision 绑定到 deterministic plan digest，后续才能继续接入删除门控。
- 本轮继续补齐：`storage-audit --delete` 增加可选 `--require-approved-plan-id`。operator 提供 plan id 后，实际删除前会查询 `artifact_storage_deletion_approvals`，只有存在同 plan id 且 `decision=approved` 的记录，并且当前 storage/DB 重新计算出的 deletion plan id/digest 与审批记录一致时才继续删除；未命中或 digest 不一致时直接失败且不删除对象。该门控默认关闭，不改变显式 `--delete` 的兼容行为；它仍不读取 payload bytes，不验证 object lock，但已把 plan digest / candidate-set match 纳入执行门禁。
- 本轮继续补齐：新增 `artifact_storage_deletion_approval()` API route，`POST /api/captures/artifact-storage-deletion-approval` 复用 `approve_artifact_storage_deletion_plan()` 写入同一 approval metadata ledger，返回 `content-addressed-artifact-deletion-approval-v1`。该 HTTP 入口便于 operator UI / 维护服务完成 deletion plan -> approval evidence 的闭环；它不保存完整 candidate key list、不读取 payload bytes、不执行删除，实际对象删除仍只能走显式 `storage-audit --delete` 并可选 `--require-approved-plan-id` 门禁。
- 本轮继续补齐：实际 `/export.warc` 现在会在导出层发出受限 digest-match revisit record。writer 只在导出时读取到的 payload sha256 与 artifact digest 一致、且存在更早的同 digest/length reference capture 时，把 response 写成 `WARC-Type: revisit`，附加 `WARC-Profile=http://netpreserve.org/warc/1.1/revisit/identical-payload-digest`、`WARC-Refers-To`、`WARC-Refers-To-Target-URI`、`WARC-Refers-To-Date` 和 `WARC-Truncated: length`，并保留截断 HTTP response header block，不重复写 duplicate body；WACZ CDXJ 继续索引实际 revisit record 的 offset/length 和原始 payload digest。该能力仍是 export-layer writer，不是 runtime content-addressed blob store、payload byte compare、access-control decision 或 replay lookup policy。
- 本轮继续补齐：实际 WARC stream 现在以 `WARC-Type: warcinfo` 开头，`application/warc-fields` body 记录 writer profile、source capture kind/id 和后续 record count，让导出文件自带来源说明；后续 request/response record 会写入 `WARC-Warcinfo-ID` 指回该 `warcinfo` record。
- 本轮继续补齐：实际 WARC request record 不再只串接 request artifact body；record block 使用 `application/http; msgtype=request`，由当前持久化证据生成 `POST` 请求行、`Host`、`Content-Length` 和 request artifact body，不伪造未保存的请求头。
- 本轮继续补齐：实际 WARC response record 不再只串接 artifact body；record block 使用 `application/http; msgtype=response`，包含 `HTTP/1.1` 状态行、capture `response_headers_json` 中保存的响应头、空行和原始 artifact body。
- 本轮继续补齐：实际 WARC response record 会把 `replay_qa.qa_version` / `replay_qa.status` / `replay_qa.failures` 映射为 `WebArchiver-Replay-QA-Version` / `WebArchiver-Replay-QA-Status` / `WebArchiver-Replay-QA-Failures` extension headers，便于导出的 WARC 独立保留轻量 replay readiness evidence。
- 本轮继续补齐：HTML/CSS response WARC record 会复用 `decide_replay_rewrite()`，把 dependency QA 摘要映射为 `WebArchiver-Dependency-QA-Status`、`WebArchiver-Dependency-QA-Checked`、`WebArchiver-Dependency-QA-Archived` 和 `WebArchiver-Dependency-QA-Missing` extension headers；缺失 content type 但 HTML-like decoded text 的 response 也会进入同一 dependency QA 决策，缺失 URL 明细仍只在 export package / dependency-index endpoint 中保留，避免 WARC header 过长。
- 未决问题：何时从单 capture WACZ export 扩展为多 capture package index 和完整 replay QA。
- 实现计划和 TDD 记录见 `docs/superpowers/plans/2026-05-16-replay-interpretation-export-v2-mvp.md`。

### 5.8 Search / Indexing v2

把当前基础搜索升级为能利用正文、结构化字段、topic 信息和脚本保存结果的检索层。

关键能力：

- full-text index
- readable text index
- structured field index
- capture / URL / script-version filters
- topic-aware ranking
- result snippets
- deduplication by content signature

本轮 5.8 启动记录：

- 已新增 `docs/superpowers/plans/2026-05-16-search-indexing-v2-mvp.md` 记录 Search / Indexing v2 MVP 的范围、决策、限制和下一步。
- 当前实现不改 DDL，继续复用 `capture_search_documents.indexed_fields_json` 承载 readable text、structured fields、topics 和 script version。
- `build_capture_search_document()` 已支持 readable text、结构化字段、topic 分数和 script version，`document` 仍作为兼容 full-text surface。
- `SearchFilters` 已扩展 capture kind、URL contains、URL id、script version；service 层已支持 indexed search 的 topic-aware ranking、snippet、按 `content_hash` 去重；本轮新增的 readable-content dedupe 会在存在 `readability_signal.useful_text_signature.digest` 时优先按正文指纹去重，缺失时回退到 raw artifact hash。
- 用户已确认 HTTP search route 应暴露 v2 参数；`/api/search` 现在接受 `capture_kind`、`url_contains`、`url_id`、`script_version`、`topic` 和 `deduplicate` 并传给 search service。
- 搜索结果现在输出 `rank_diagnostics`，解释 matched field 权重、field score、topic bonus 和 total rank；按 content hash 去重时，保留结果会记录 dropped duplicate capture 的最小明细。
- 本轮继续补齐：对照 Apache Lucene 后，indexed search 增加 lightweight query analyzer，把 query 拆成 Unicode word terms；数据库预过滤要求每个 term 至少在 `CaptureSearchDocument.document` 中出现，序列化阶段允许 terms 分散命中 readable text、structured fields 等 indexed fields，再用现有 field weights 和 topic bonus 排序。纯标点 query 不会退化成 match-all。
- 本轮继续补齐：对照 Lucene UnifiedHighlighter 的 snippet evidence 边界后，indexed search 结果新增 `snippet_diagnostics`，记录 snippet `source_field` 和该字段命中的 analyzed terms；本轮进一步加入 `term_field_matches`，列出每个 analyzed term 分别命中的 indexed fields，让跨字段多词 query 的解释不只依赖最终 snippet 来源字段。原有 `snippet` 字符串保持兼容。完整 query phrase 不在 snippet source field 中时，snippet 会回退到该字段实际命中的 analyzed term 定位，避免跨字段多词 query 只能截取字段开头。
- 本轮继续补齐：对照 Tantivy 的 indexed / stored field 分离后，`build_capture_search_document()` 会先构造完整 `_search_vector_document` 供 `search_vector` 写入使用，再把长文本字段压缩为 bounded stored preview；`indexed_fields_json.search_document_storage.profile=tantivy-inspired-indexed-vs-stored-text-v1` 会记录 `max_stored_text_chars`、`stored_text_truncated` 和 `indexed_but_not_fully_stored_fields`，避免 `capture_search_documents.document` 在十亿级 URL / 千亿次 crawl 下变成 artifact 之外的第二份全文仓库；indexed search 若命中只存在于 indexed-but-not-fully-stored text 中，会保留 FTS 命中，并在 `snippet_diagnostics.stored_text_truncated=true` 标明 snippet 只能来自 bounded stored preview。
- 本轮继续补齐：对照 SolrWayback 的 archive-native search facets 后，`search.service.summarize_search_facets()` 会从搜索结果汇总 `capture_kind`、`http_status`、`matched_fields` 和 `search_source`；`GET /api/search?include_facets=true` 会在默认 `items` 外附加 `facets`，默认不带该参数时响应形状保持兼容。这只是轻量结果侧聚合，还不是 Solr 级倒排索引 facets。
- 未决问题：真正的数据库 full-text/indexed predicate、script-owned structured table ingestion，以及 content signature 与 artifact hash 是否需要分离。

## 5A. 5.1-5.8 当前完成度审计

本节是 2026-05-16 本轮逐项审查后的 prompt-to-artifact 记录。判定依据不是“计划存在”，而是当前仓库里的迁移、ORM、API 挂载、service 行为和测试证据。

| 项目 | 当前完成度 | 代码/文档证据 | 剩余边界 |
|------|------------|----------------|----------|
| 5.1 | v1 已完成，本轮补齐 strategy descriptor 审计、pacing policy 快照、数据库 strategy 版本对象、candidate creation API、人工 activation API、evaluation policy 记录和最小 strategy scorecard；本轮继续补齐 active strategy `ranking_factors` 对 live projection / run-next 排序的真实生效 | `migrations/versions/0025_add_frontier_jobs_and_attempts.py`、`0018_add_frontier_decision_audits.py`、`0019_add_frontier_leases.py`、`0024_add_topic_frontier_state_table.py`、`0029_add_frontier_strategy_versions.py`；ORM: `CrawlJob`、`FrontierAttempt`、`TopicFrontierState`、`FrontierDecisionAudit`、`FrontierLease`、`FrontierStrategyVersion`；`src/webarchiver/frontier_strategy.py` 定义 `single-topic-best-first-v1` descriptor；默认 `CrawlJob.policy_snapshot_json` 和 run-next `decision_json.strategy` 会记录 strategy version、ranking factors、pacing policy 阈值和 `evaluation_policy`；`FrontierRunner.project_frontier()` 会先按 domain eligibility / suppression 硬门槛分组，再按当前 active strategy 的 `ranking_factors` 排序，默认仍是 topic + branch yield、uncertainty、path priority 和 render hint；人工激活的数据库 strategy 调整 `ranking_factors` 后会改变 live ordering，不再只影响 audit / scorecard；run-next `decision_json.candidate_snapshot` 会保存本次投影前 25 个候选的有界重放字段快照；run-next 会优先读取 active `frontier_strategy_versions` row；`GET /api/frontier/strategy-versions` 可查看 strategy version；`POST /api/frontier/strategy-versions` 可创建 candidate version，并追加未复审 `frontier_strategy_candidate_created` learning event；`POST /api/frontier/strategy-versions/{strategy_version_id}/activate` 可人工激活 strategy version，并追加 reviewed `frontier_strategy_manually_activated` learning event；`POST /api/frontier/strategy-scorecard` 可基于最近 `frontier_attempts` 生成 historical outcome scorecard、discovery-yield metrics、saved-information yield metrics、从 `record_identity_evidence` 派生的 `saved_identity_evidence_hit_rate` / `mean_saved_identity_digest_count`、search-index yield metrics、`shadow_replay` selected-only score comparison 和带 `skipped_reasons` / `truncated_snapshots` 诊断的 `candidate_snapshot_replay` bounded snapshot comparison；changed-ranking candidate 若缺少 replay 证据会返回 `candidate_snapshot_replay_evidence_missing`，若 replay 证据来自截断快照会返回 `candidate_snapshot_replay_truncated`，若 replay 只覆盖部分 decision audit 会返回 `candidate_snapshot_replay_incomplete`，若 baseline replay 无法复现原始 live selected URL 会返回 `candidate_snapshot_replay_baseline_mismatch`；测试：`tests/unit/test_db_models.py`、`tests/unit/test_frontier_runner.py`、`tests/unit/test_app_route_mounts.py`、`tests/unit/test_frontier_strategy.py`、`test_run_next_records_frontier_strategy_descriptor_in_decision_audit`、`test_run_next_records_bounded_candidate_snapshot_in_decision_audit`、`test_run_next_uses_active_database_frontier_strategy_descriptor`、`test_project_frontier_uses_active_database_frontier_strategy_ranking_factors_for_live_order`、`test_create_frontier_strategy_version_adds_candidate_and_learning_event`、`test_activate_frontier_strategy_version_marks_previous_active_inactive_and_records_review_event`、`test_evaluate_frontier_strategy_scorecard_summarizes_historical_attempts`、`test_evaluate_frontier_strategy_scorecard_summarizes_discovery_yield`、`test_evaluate_frontier_strategy_scorecard_summarizes_saved_information_yield`、`test_evaluate_frontier_strategy_scorecard_summarizes_saved_record_identity_evidence`、`test_evaluate_frontier_strategy_scorecard_summarizes_search_index_yield`、`test_evaluate_frontier_strategy_scorecard_includes_shadow_replay_score_comparison`、`test_evaluate_frontier_strategy_scorecard_replays_bounded_candidate_snapshots`、`test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_uses_truncated_snapshots`、`test_evaluate_frontier_strategy_scorecard_blocks_activation_when_changed_ranking_has_partial_snapshot_replay`、`test_evaluate_frontier_strategy_scorecard_blocks_activation_when_baseline_snapshot_replay_mismatches_live_selection`、`test_frontier_strategy_scorecard_route_delegates_to_frontier_runner` | candidate snapshot replay 仍是 bounded candidate snapshot comparison；`airbyte-singer-inspired-saved-record-identity-v1` 只是 compact digest evidence，不保存 raw record、不建立 entity store、不是 deduplication decision；还没有持久化完整候选池并执行 full candidate-set counterfactual decision replay；attempt 的 discovered yield / saved information summary 仍偏轻；live ordering 仍限制在 runner 已知 ranking factor 集合内 |
| 5.1 evidence coverage | v1 已完成，scorecard 现在把 yield evidence coverage counts 与 yield 指标一起输出 | `POST /api/frontier/strategy-scorecard` 的 counts 包含 `discovery_evidence_attempts`、`saved_information_summary_attempts` 和 `search_index_matchable_attempts`；测试：`test_evaluate_frontier_strategy_scorecard_reports_yield_evidence_coverage` | coverage counts 仍是 attempt/result JSON 与 search-index capture key 的最小覆盖度，不是完整 candidate-set 或 fetch side-effect replay |
| 5.2 | v1 已完成，本轮补齐 rolling yield、rolling latency capacity、慢成功 cooldown、低收益 cooldown 和 branch-yield 来源 | `HostBudgetState` + 迁移 0026；`FrontierRunner.run_next()` 使用 in-flight、allowed concurrency、status、cooldown、rolling yield 和 rolling latency effective concurrency；host 级 `BranchYieldMetric` 会在调度前同步到 `HostBudgetState.rolling_yield_score`；低收益 host（`rolling_yield_score <= -50`）或高延迟 host（`rolling_latency_ms >= 5000`）的有效并发会被保守压到 1；极低收益 host（`rolling_yield_score <= -80`）会写入 10 分钟 host budget cooldown；run-next 成功路径会用实际执行耗时更新 `rolling_latency_ms`，并把 `execution_latency_ms` 写入 attempt result；慢成功（单次执行耗时 `>= 10000ms`）会写入 5 分钟 host budget cooldown；attempt snapshot 记录 `allowed_concurrency`、`effective_allowed_concurrency`、`rolling_yield_score` 和 `rolling_latency_ms`；`expire_stale_leases()` 会过期 lease、attempt 并归还 in-flight；API: `/api/frontier/host-budgets`、`/policy`、`/leases/expire-stale`、`/{frontier_id}/retry|revisit|retire|suppress`；测试：`test_run_next_blocks_host_when_budget_policy_is_paused`、`test_run_next_blocks_host_when_budget_policy_cooldown_is_active`、`test_run_next_caps_low_yield_host_budget_to_single_effective_concurrency`、`test_run_next_syncs_branch_yield_metric_into_host_budget_before_capacity_check`、`test_run_next_sets_host_budget_cooldown_for_extremely_low_branch_yield`、`test_run_next_caps_high_latency_host_budget_to_single_effective_concurrency`、`test_run_next_records_effective_host_budget_concurrency_in_attempt_snapshot`、`test_run_next_updates_host_budget_rolling_latency_from_execution_duration`、`test_run_next_sets_short_host_budget_cooldown_after_slow_success`、host capacity / stale lease 系列测试 | adaptive cooldown 仍是最小实现；latency/yield thresholds 已进入 strategy descriptor，但还不是数据库一等策略 |
| 5.3 | v1 已完成，本轮补齐 active scorer 消费缺口、DOM context 负向 evidence、紧凑 topic link edge aggregate、bounded arc stream helper、API export endpoint 和 deterministic training/validation holdout evidence | 迁移 0028、0031；ORM: `TopicScorerVersion`、`TopicLearningRun`、`BranchYieldMetric`、`TopicLinkObservation`、`TopicLinkEdge`；service: `TopicLearningService`；graph helper: `webarchiver.graph.topic_link_edges.build_topic_link_arc_stream()`；API: `/api/topic-review/learning-runs`、`/scorer-versions`、`/branch-yield-metrics`、`/topic-link-arc-stream`；frontier projection 会读取 active `TopicScorerVersion`，用对应 scorer version 的 host branch yield 调整排序，并在 run-next decision audit 里记录非默认 scorer version；baseline script topic link observation scoring 会读取 active scorer 参数并把 scorer version 写入 observation score；topic link scorer 会把 `nav` / `aside` / `sidebar` / `related` / `comment` 等 DOM region 记录为 `boilerplate_region_penalty`，降低模板、推荐和评论区链接的 topic hit prediction；`record_topic_link_observation()` 会在 source / target URL id 都已知时维护 `topic_link_edges` source -> target URL-ID 聚合，保留 observation count、last/max topic score 和 last scorer version，原始 observation 继续保存 anchor/context 审计 evidence；`build_topic_link_arc_stream()` 和 `GET /api/topic-review/topic-link-arc-stream` 输出只含 URL integer ids 和聚合统计的 bounded compact arc stream，按 `(source_url_id, target_url_id)` keyset cursor 翻页，默认 1000 / 硬上限 10000，避免 graph export payload 携带可读 URL、anchor 或 surrounding text；training export / snapshot、learning run creation 和 branch-yield recompute 未显式传参时默认使用 active scorer version；learning run 的 candidate 参数与 baseline evaluation 会继承 active scorer weights/thresholds；learning run 的 evaluation report 会输出 `training_validation_split.profile=topic-learning-deterministic-holdout-v1`，按 `url_id % 5 == 0` 记录 train/validation label counts 与 validation metrics，`GET /api/topic-review/scorer-versions` 的 `model_ops_summary` 会在可用时输出 `validation_holdout`；测试：`tests/unit/test_topic_learning.py`、`test_topic_review_routes.py`、`test_topic_link_scorer.py`、`tests/unit/test_script_context.py`、`tests/unit/test_db_models.py`、`tests/unit/test_topic_link_graph.py`、`test_score_topic_link_penalizes_boilerplate_context_regions`、`test_record_discovered_urls_applies_boilerplate_region_penalty_to_topic_evidence`、`test_project_frontier_uses_branch_yield_for_active_topic_scorer_version`、`test_run_next_records_active_scorer_version_in_decision_audit`、`test_record_discovered_urls_uses_active_topic_scorer_version_for_observation_scores`、`test_script_context_records_compact_topic_link_edge_for_observation_url_ids`、`test_script_context_does_not_create_compact_edge_without_both_url_ids`、`test_build_topic_link_arc_stream_returns_bounded_integer_arcs_without_urls`、`test_build_topic_link_arc_stream_uses_keyset_cursor`、`test_build_topic_link_arc_stream_caps_unbounded_limits`、`test_topic_review_topic_link_arc_stream_endpoint_delegates_to_graph_helper`、`test_topic_review_topic_link_arc_stream_rejects_partial_cursor`、`test_export_training_examples_defaults_to_active_topic_scorer_version`、`test_create_learning_run_defaults_to_active_topic_scorer_version`、`test_recompute_branch_yield_metrics_defaults_to_active_topic_scorer_version`、`test_create_learning_run_reports_deterministic_train_validation_split`、`test_list_scorer_versions_model_ops_summary_includes_validation_holdout` | 仍缺时间切分 backtest、在线 A/B、完整漂移检测、周期 scheduler；active scorer 参数尚未成为所有历史 score 的重算机制；`topic_link_edges` / arc stream endpoint 不是完整压缩 hyperlink graph store 或 random-access offset index |
| 5.4 | MVP 已完成，本轮补齐 Generated Spec manifest review summary 和 API 请求开关 | `src/webarchiver/ai/generated_spec.py` 定义 `GeneratedSpecV1`；Claude provider 支持 `generate_spec()`；`POST /api/generated-scripts` 接受 JSON boolean `use_generated_spec` 并转发到 workflow，非 boolean 会返回 `400`；`GeneratedScriptWorkflow.create_and_optionally_trial(use_generated_spec=True)` 编译到 legacy script trial plan，并把 `generated_spec`、`generated_spec_review_summary`、`generated_spec_comparable` 和 `compiled_script_plan` 持久化到 generated run generation evidence；generated run 列表/详情输出 `generated_spec_manifest_summary.profile=airbyte-inspired-generated-spec-manifest-summary-v1`、`manifest_hash`、`record_identity`、`workflow_graph` 和 route/capability 摘要，供 operator diff declarative manifest；测试：`tests/unit/test_generated_spec_v1.py`、`test_claude_provider.py`、`test_generated_workflow.py`、`test_generated_script_runs.py`、`test_generated_scripts_api.py`、`test_generated_workflow_can_compile_generated_spec_for_trial_path`、`test_create_generated_script_passes_use_generated_spec_flag`、`test_create_generated_script_rejects_non_boolean_use_generated_spec`、`test_generated_script_run_summary_reads_generated_spec_compiled_plan_quality_metadata`、`test_generated_spec_manifest_summary_hash_is_stable_for_reordered_comparable_spec`、`test_generated_spec_manifest_summary_is_absent_for_legacy_generation` | 仍是 trial fallback 切片，未成为 route-package-native runtime；matcher 词汇仍限 exact/prefix path；尚无独立 persisted spec review events / activation state |
| 5.5 | MVP 已完成 | `src/webarchiver/runtime_capabilities.py` 定义 runtime capability、mode、decision 和 browser escalation；`generated_policy.py` 映射 legacy generated capability 并保留 non-runtime capability evidence；workflow 写入 run-level runtime capability evidence；测试：`tests/unit/test_runtime_capabilities.py`、`test_generated_workflow.py` | browser-first review grant 来源未最终确定；browser escalation signal 尚未接入真实 capture/page classifier/benchmark |
| 5.6 | MVP 已完成 | `src/webarchiver/structured_tables.py` 定义 script-owned structured table spec、DDL simulate、placement、lineage 和 gate decision；`GovernanceService.decide_structured_table_ddl()` 接入脚本 gate 与 placement；测试：`tests/unit/test_structured_table_governance.py`、`test_governance.py` | 尚不执行真实 DDL；缺少正式 table lineage catalog、row ingestion helper 和 re-review event API |
| 5.7 | MVP 已完成，本轮补齐独立 dependency-index endpoint、WACZ embedded replay adapter descriptor、WACZ component descriptors、最小 CDXJ descriptor、最小 pages JSONL descriptor 和单 capture WACZ zip export | `src/webarchiver/replay/export.py` 提供 content-type-aware rewrite decision 与 dependency index；`build_capture_export_package()` 输出 dependency indexes、dependency QA、failure evidence、`replayweb-page-service-worker-adapter` descriptor，以及 `portable_formats.wacz.component_descriptors` 中的 `warc_records`、`cdxj_index`、`pages_manifest`、`datapackage_manifest`、`datapackage_digest` 生成状态；`cdxj_index` 会从 response WARC records 派生 `minimal-cdxj-descriptor`，目标路径为 `indexes/index.cdxj`；实际 `.wacz` 的 CDXJ 会写入 response WARC record `offset`、record byte `length`，并让 `digest` 复用实际 WARC record 的 `WARC-Payload-Digest`；`pages_manifest` 会派生 `minimal-wacz-pages-jsonl-descriptor`，目标路径为 `pages/pages.jsonl`，并在可用时复用 `search.readable_text_extraction` 的 title / heading 派生 metadata；`build_capture_wacz()` 和 `GET /api/captures/{capture_kind}/{capture_id}/export.wacz` 会生成单 capture WACZ zip，包含 WARC、CDXJ、pages JSONL、datapackage 和 digest；`GET /api/captures/{capture_kind}/{capture_id}/dependency-index` 可直接查看 dependency indexes / QA；测试：`tests/unit/test_replay_export_v2.py`、`test_capture_manifest.py`、`test_capture_routes.py`、`test_build_capture_export_package_generates_cdxj_index_descriptor_for_wacz`、`test_build_capture_export_package_uses_search_document_title_for_wacz_pages_manifest`、`test_build_capture_wacz_packages_single_get_capture_components`、`test_build_capture_wacz_cdxj_digest_is_derived_from_exported_payload`、`test_build_capture_wacz_uses_search_document_title_for_pages_jsonl`、`test_export_capture_wacz_returns_wacz_response` | 不是完整浏览器回放 QA；CDXJ 和 pages JSONL 仍是单 capture 产物，不是 package-level 多 capture index / manifest file；datapackage metadata 仍是最小 descriptor |
| 5.8 | MVP 已完成，本轮补齐 lightweight query analyzer、snippet diagnostics、indexed-vs-stored text split 和 opt-in facets | `capture_search_documents.indexed_fields_json` 承载 readable text、structured fields、topics、script version；`SearchFilters` 支持 v2 filters；`/api/search` 暴露 capture_kind/url/url_id/script_version/topic/deduplicate；结果含 rank diagnostics、snippet、snippet diagnostics、content-hash dedup；indexed search 会把多词 query 拆成 terms，要求所有 terms 出现在 document 中，并允许 terms 分散命中 readable text、structured fields 等 indexed fields；`snippet_diagnostics.term_field_matches` 会列出每个 analyzed term 命中的 indexed fields；snippet 定位会在完整 phrase 缺失时回退到 source field 命中的 analyzed term；纯标点 query 不会 match-all；`build_capture_search_document()` 会用 `_search_vector_document` 保留完整 FTS source，并用 `indexed_fields_json.search_document_storage.profile=tantivy-inspired-indexed-vs-stored-text-v1` 记录 bounded stored preview 截断证据；`snippet_diagnostics.stored_text_truncated=true` 会说明命中可能来自 indexed-but-not-fully-stored text；`include_facets=true` 会返回 `capture_kind` / `http_status` / `matched_fields` / `search_source` facets；测试：`tests/unit/test_search_indexing.py`、`tests/unit/test_search_indexing_v2.py`、`test_search_routes.py`、`test_search_service.py`、`test_build_capture_search_document_bounds_stored_text_without_losing_vector_source`、`test_upsert_capture_search_document_uses_unbounded_vector_source_for_truncated_documents`、`test_search_captures_keeps_fts_hits_when_terms_are_indexed_but_not_fully_stored`、`test_search_captures_matches_multi_term_query_across_indexed_fields`、`test_search_captures_builds_indexed_snippet_around_analyzed_term_when_phrase_is_absent`、`test_search_captures_does_not_treat_punctuation_only_query_as_match_all`、`test_summarize_search_facets_counts_archive_search_dimensions`、`test_search_route_can_include_archive_search_facets` | 还未使用数据库 native full-text index；script-owned structured table ingestion 尚未接入搜索；snippet diagnostics 不是完整 Lucene UnifiedHighlighter 式 passage scorer；facets 目前是结果侧轻量聚合，不是 Solr 级索引 facets；stored preview 截断后，完整 snippet/highlight 仍需回 artifact 或后续 derived corpus 获取 |

本轮 Crawler-Commons / sitemap discovery 补充：

- 新增 `docs/external-project-research/crawler-commons/README.md`，把 robots.txt、sitemap parser、`SiteMap` / `SiteMapIndex`、`lastmod`、`changefreq`、`priority` 和 strict sitemap location scope 记录为主线 2 调度层参考。
- 新增 `src/webarchiver/scheduler/sitemaps.py`，提供最小 `parse_sitemap()` 原语，支持 XML `urlset`、XML `sitemapindex`、text sitemap、gzip sitemap body、RSS feed 和 Atom feed；URL entries 会保留 `lastmod`、`changefreq`、`priority` 并派生 0-100 `priority_hint`，RSS/Atom entries 会从 feed timestamp 派生 `lastmod`。
- 本轮继续补齐：XML sitemap body 开头的 UTF-8 BOM 会在 sitemap 类型判定前移除，避免有效 XML 被误判为 text sitemap。
- 本轮继续补齐：同一个 sitemap/feed body 内重复 URL 会在解析阶段稳定去重，并保留第一次出现的 `lastmod`、`changefreq`、`priority_hint`、`revisit_hint` 等 hints，避免后续 frontier enqueue 生成重复候选。接入 `sitemap_frontier_ingest.py` 后，ingest 入口还会在调用共享 URL ingest 前用 `scheduler.url_identity.compact_frontier_duplicate_key()` 做 canonical duplicate 抑制；大小写 host、fragment、常见 tracking query 和尾部 slash 等规范化后相同的 URL spelling 只消耗一次 sitemap ingest `limit`，避免十亿级 URL frontier 被 sitemap canonical variants 放大。
- 本轮继续补齐：缺少 `loc` 的 XML URL entry 会记录 `ignored sitemap url entry without loc` warning，避免 sitemap 结构问题静默消失。
- 本轮继续补齐：缺少 `loc` 的 sitemap index child ref 会记录 `ignored sitemap index entry without loc` warning，避免 child sitemap 发现入口静默消失。
- 本轮继续补齐：缺少 link 的 RSS/Atom feed entry 会记录 `ignored RSS sitemap item without link` / `ignored Atom sitemap entry without link` warning，避免 feed sitemap URL 候选静默消失。
- 本轮继续补齐：XML sitemap、RSS 和 Atom 中非法 `lastmod` / feed timestamp 会记录 `ignored invalid sitemap lastmod` warning，不会静默变成空 recrawl hint。
- 本轮继续补齐：XML sitemap 中非法 `changefreq` 会记录 `ignored invalid sitemap changefreq` warning，非数字、non-finite priority 或越界 `priority` 会记录 `ignored invalid sitemap priority` warning，并且不会生成 `priority_hint`，避免把站点错误 hint 静默变成调度证据。
- 本轮继续补齐：有效 sitemap `changefreq` 会保守派生为 `revisit_hint`，其中 `always` / `hourly` -> `rapid`，`daily` / `weekly` -> `normal`，`monthly` / `yearly` -> `slow`，`never` -> `rare`；这是供 `refetch_policy` 消费的 evidence，不会绕过 topic relevance、host budget 或 branch yield。
- 本轮继续补齐：sitemap index child ref 只保留 `loc` / `lastmod`；如果 child sitemap 上误放 URL 级 `changefreq` / `priority`，会记录 `ignored sitemap index changefreq` / `ignored sitemap index priority` warning，不会把 sitemap refresh hint 和 URL frontier hint 混在一起。
- 本轮继续补齐：sitemap index child ref 使用 same-site sitemap index scope，允许同 scheme + 同 host 但不同目录的 child sitemap；URL entry 仍保留 sitemap file location 的目录前缀约束。
- 本轮继续补齐：gzip sitemap body 解压失败时，`parse_sitemap()` 返回 `ParsedSitemap(kind="invalid")` 和 `invalid gzip sitemap body` warning，而不是让 scheduler primitive 抛异常。
- `parse_sitemap()` 默认按 sitemap location scope 丢弃跨 scheme、跨 host 或跨目录 URL，并把拒绝原因写入 warnings；这避免 sitemap discovery 在接入 frontier 前就绕过站点边界。
- 本轮继续补齐：`parse_robots_sitemaps()` 现在会从 robots.txt body 提取大小写不敏感的 `Sitemap:` 绝对 HTTP(S) URL refs，剥离 whitespace-prefixed inline comments，去重并记录空值、相对 URL 和非 HTTP(S) URL warnings；它仍不下载 sitemap、不直接覆盖 topic relevance。
- 本轮继续补齐：新增 `src/webarchiver/sitemap_frontier_ingest.py`，把已解析 `ParsedSitemap.urls` 转为共享 URL ingest、`TopicFrontierState` 候选和 `sitemap_url_discovered` frontier learning event；sitemap `priority_hint` 只提升 `priority_score`，不会伪造成 `topic_score`，`lastmod` / `changefreq` / `revisit_hint` / parser warnings 会进入 `metadata_json.sitemap_discovery` 和 learning event evidence。当前仍没有接入网络下载或递归 sitemap index 调度。
- 测试：`tests/unit/test_sitemaps.py` 覆盖 XML urlset hints、`changefreq` -> `revisit_hint` 映射、重复 URL 去重、strict scope filtering、sitemap index child refs、text sitemap、gzip sitemap body、invalid gzip warning、RSS feed 和 Atom feed；`tests/unit/test_sitemap_frontier_ingest.py` 覆盖 sitemap entry 创建/更新 `TopicFrontierState` 和 `FrontierLearningEvent`。

本轮额外修正的文档事实：

- `docs/schema.md` 已更新：迁移 0025 重新引入的是新的 `crawl_jobs` run control 表，不是旧 `crawl_frontier` 队列表的恢复；`frontier_attempts`、`host_budget_states`、`frontier_learning_events`、`topic_scorer_versions`、`topic_learning_runs` 和 `branch_yield_metrics` 都已列为当前 ORM 映射事实。
- 5.2 的 operator host budget policy 已从“API 可写字段”提升为真实调度约束；测试覆盖暂停 host 与 host-budget cooldown 两种阻断。
- 本轮补齐：frontier projection 会读取 active `TopicScorerVersion`，branch yield 查询不再固定只消费默认 `topic-link-rule-v1`；run-next 的 decision audit 会记录非默认 scorer version，便于追踪某次 frontier decision 使用了哪版学习结果。
- 本轮继续补齐：baseline script topic link observation scoring 会读取 active `TopicScorerVersion` 的权重和阈值；`TopicReviewService.export_training_examples()` / snapshot 未显式传入 scorer version 时也会使用 active scorer version，避免训练数据默认永远标成 `topic-link-rule-v1`。
- 本轮继续补齐：`TopicLearningService.create_learning_run()` 和 `recompute_branch_yield_metrics()` 未显式传入 scorer version 时也会使用 active scorer version，学习运行和 branch-yield 重算不再默认固定回 `topic-link-rule-v1`；candidate 参数和 baseline evaluation 也会继承 active scorer 的 weights/thresholds。
- 本轮继续补齐：对照 ACHE link classifier 和 Frontera metadata/state 边界后，topic link scorer 会消费抽取层记录的 DOM region；`nav`、`aside`、`sidebar`、`related`、`comment` 等区域会写入 `boilerplate_region_penalty`，让模板、推荐和评论区链接在 observation/frontier score 中可审计地降权。
- 本轮继续补齐：对照 Vespa feature logging 后，baseline script 写入 topic link observation 的 `score_json` 现在包含 `feature_log`，记录 same_domain、likely_content_path、looks_like_trap、dom_region、source_page_score 和 `matched_signals`；同一份 feature log 会同步保存到 `TopicFrontierState.metadata_json.topic_feature_log` 并进入 training example features。training snapshot evaluation report 会汇总 `feature_log_coverage_rate`、`matched_signal_counts` 和 trap feature count，让后续训练/评估可以复现输入特征并审查特征日志覆盖率，而不是只能看到加权后的 `breakdown`。
- 本轮继续补齐：正式 `TopicLearningService.create_learning_run()` 的 candidate evaluation report 也会汇总 `feature_log_coverage_rate`、`matched_signal_counts` 和 trap feature count；`GET /api/topic-review/scorer-versions` 的 `model_ops_summary` 会暴露 `feature_log_coverage_rate`、`feature_log_coverage_status`（missing / partial / complete）和 trap feature count，避免 operator 为了判断样本特征质量而解析完整 `evaluation_report`。
- 本轮继续补齐：正式 learning run 的 candidate evaluation report 会附加 `training_validation_split.profile=topic-learning-deterministic-holdout-v1`，按 `url_id % 5 == 0` 形成 deterministic validation holdout，记录 train/validation label counts、validation metrics 和 `not_time_based_backtest` / `not_online_ab_test` 限制说明；`GET /api/topic-review/scorer-versions` 的 `model_ops_summary.validation_holdout` 会给 operator 暴露 validation example count、label counts、positive pass count 和 false positive regression。当前 split 只是可复现 holdout evidence，不改变 candidate threshold 推导或 auto-activation gate。
- 本轮补齐：frontier strategy 已从裸字符串提升为版本化 descriptor；默认策略为 `single-topic-best-first-v1`，其 ranking factors 会进入 crawl job policy snapshot 和 decision audit。
- 本轮补齐：host budget `rolling_yield_score` 已参与 effective concurrency；低收益 host 会被保守压到单并发，attempt snapshot 会记录 configured 与 effective concurrency，便于复盘。
- 本轮补齐：run-next 成功路径会用实际执行耗时更新 `rolling_latency_ms`，并把 `execution_latency_ms` 和更新后的 rolling latency 写入 attempt 证据。
- 本轮继续补齐：host budget `rolling_latency_ms` 已参与 effective concurrency；高延迟 host 会被保守压到单并发。
- 本轮继续补齐：慢成功会写入 host budget cooldown；单次执行耗时 `>= 10000ms` 会给该 host 设置 5 分钟 cooldown。
- 本轮继续补齐：pacing 阈值已进入 frontier strategy descriptor；crawl job policy snapshot 和 decision audit 都会记录这些阈值。
- 本轮继续补齐：对照 Scrapy AutoThrottle 的 download slot / latency / target concurrency 边界后，新增 `GET /api/frontier/host-pacing-profile` 和 `scrapy-autothrottle-inspired-host-pacing-profile-v1`。该 profile 从 bounded runtime projection 与 `host_budget_states` 聚合 scheduler selectable / waiting / suppressed counts、`wait_reason_counts`（如 `domain_cooldown`、`frontier_next_eligible`、`robots_crawl_delay`）、host budget status counts、saturated host budget count、cooldown host budget count 和 rolling latency / target latency / adaptive delay 覆盖度；limitations 包含 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_runtime_autothrottle_controller`、`raw_urls_not_returned` 和 `not_worker_lease`，用于 operator 判断等待压力来源，不保存 raw URL，也不自动调整 throttle。
- 本轮继续补齐：`host_pacing_profile()` 现在返回 `sample_coverage`，分别暴露 runtime projection 样本和 `host_budget_states` 样本的 limit / count / truncated 状态。实现使用 `limit + 1` probe 判断 `projection_truncated` 与 `host_budget_truncated`，避免十亿级 URL / host budget 规模下把 bounded pacing profile 误读为完整 frontier 或完整 host budget 表扫描。测试：`test_host_pacing_profile_summarizes_wait_reasons_and_host_budget_pressure_without_urls`。
- 本轮继续补齐：host 级 branch yield metric 会同步到 `HostBudgetState.rolling_yield_score`，让学习得到的 branch yield 不只影响排序，也影响 host pacing。
- 本轮继续补齐：frontier ranking 会同时消费 host 和 path signature branch yield；同一 host 下 `/post/:id`、`/search/:id` 等不同 path signature 会得到不同的有界 `branch_yield_adjustment`，并由 `test_project_frontier_applies_path_signature_branch_yield_within_same_host` 和 `test_project_frontier_caps_combined_host_and_path_branch_yield_adjustment` 覆盖。host pacing 仍只同步 host 级 branch yield 到 `HostBudgetState.rolling_yield_score`，避免把单一路径分支的低收益扩大成整站 cooldown。
- 本轮继续补齐：极低 rolling yield 会写入 host budget cooldown；`rolling_yield_score <= -80` 会给该 host 设置 10 分钟 cooldown。
- 本轮继续补齐：`frontier_strategy_versions` 已成为数据库一等对象；run-next、projection / diagnose 会优先消费 active strategy descriptor；没有 active row 或 active row 的 descriptor_json 已损坏 / 不再符合当前 runner 校验时，会回退到内置 `single-topic-best-first-v1`，避免 audit 误报无效 strategy version 正在生效。active row 无效时，`GET /api/frontier/next-decision` 和 `frontier_decision_audits.decision_json.strategy` 会附加 `strategy.runtime_resolution`，用 `invalid_active_descriptor`、被忽略的 version id/version、fallback version 和 validation error 说明为什么 live ordering 使用默认策略；`test_next_decision_invalid_active_strategy_clears_stale_runtime_strategy` 覆盖旧 runtime strategy 不会在无效 active row 后继续泄漏。
- 本轮继续补齐：frontier strategy list / candidate creation / activation API 已建立；`GET /api/frontier/strategy-versions` 可查看 strategy version，并在每行 `descriptor_validation` 中标明存量 descriptor 当前是 `valid` 还是 `invalid`，附带 validation error 便于 operator 在 activation 或 runtime fallback 前发现损坏 row；`POST /api/frontier/strategy-versions` 会创建 candidate version 并记录未复审的 `frontier_strategy_candidate_created` learning event，`POST /api/frontier/strategy-versions/{strategy_version_id}/activate` 会在 mutation 前校验 descriptor，并且 activation 会先运行同一套 scorecard gate；如果 scorecard 输出 `activation_blockers` 或 `eligible_for_activation=false`，接口会返回 `frontier strategy activation blocked: ...`，不会切换 active row；通过 gate 后才会切换同名 active strategy，记录 reviewed `frontier_strategy_manually_activated` learning event。`test_activate_frontier_strategy_version_rejects_scorecard_activation_blockers_without_mutation` 覆盖 blocker 路径不会修改 active strategy。
- 本轮继续补齐：frontier strategy creation / activation 会校验 strategy name；当前只允许创建和激活 runner 会消费的 `single-topic-best-first`，其他 row 返回 `unsupported frontier strategy name`，避免治理面出现“已创建/已激活但永不生效”的策略版本。
- 本轮继续补齐：frontier strategy creation / activation 会校验 descriptor_json；未知或重复的 ranking factors、未知 pacing key、非整数 pacing value 或负数毫秒/秒阈值会返回 `invalid frontier strategy descriptor`，并且不会创建 candidate 或修改 active strategy。
- 本轮继续补齐：对照 ACHE 后，frontier strategy descriptor 增加 `focus_policy`，把 `soft-focus` + `score` 和 `hard-focus` + `discard` 做成可审计、可校验的策略字段，并写入 crawl job policy snapshot / decision audit。当前 `hard-focus` 会在 source URL 的 topic score `<= 0` 时，把该 source 发现的候选标记为 `hard-focus-source-irrelevant` suppression；`soft-focus` 仍保留候选进入评分。
- 本轮继续补齐：对照 Google robotstxt / RFC 9309 后，frontier strategy descriptor 增加 `robots_policy`，默认记录 `respect_allow_disallow=true`、`respect_crawl_delay=true` 和 `respect_request_rate=true`；descriptor 校验允许 operator 关闭 crawl-delay / request-rate hint，但不允许关闭 allow/disallow 边界。
- 本轮继续补齐：对照 Crawlee 后，frontier strategy descriptor 增加 `queue_policy`，默认记录运行时投影队列模型、priority ordering、canonical URL 去重、`max_retries=3` 和 `session_pool=not_configured`；descriptor 校验允许声明 `queue_model=durable_request_queue`、`ordering=priority/fifo/lifo`、`dedupe_scope=canonical_url/none` 和 host/domain scoped session pool，但这些当前只是审计边界，不会创建新的持久 request queue。
- 本轮继续补齐：对照 Apache StormCrawler 的 status update / topology stage 模型后，`GET /api/frontier/next-decision` 新增 `status_flow_summary.profile=stormcrawler-inspired-url-status-v1`，把 runtime frontier projection 的 `status_counts` 聚合为 `scheduler_selectable`、`waiting`、`suppressed`、`terminal` 和 `unknown` stage counts，作为同步 run-next 拆成 stage 化 worker 流之前的观测边界。
- 本轮继续补齐：对照 Heritrix3 的 frontier / crawl job 可观察性后，`GET /api/frontier/next-decision` 新增 `frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1`，按 apex host 汇总 runtime frontier projection 的 queue count、bounded queue list、eligible / blocked / suppressed / terminal / unknown counts、`next_eligible_at` 和 `max_priority`；`POST /api/frontier/run-next` 会把同一摘要持久化到 `frontier_decision_audits.decision_json.frontier_queue_summary`，便于事后审计 host queue 压力，但它仍不是完整持久 request queue。
- 本轮继续补齐：serialized decision item 新增 `decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1`，让 `next-decision.selected` 和 persisted candidate snapshot item 都携带 status / domain eligibility / suppression / time 规则证据，避免 operator 只能从最终排序结果反推 URL 为什么可执行、等待或被抑制。
- 本轮继续补齐：对照 ACHE 的 relevance metadata 后，capture manifest 会在有 `TopicFrontierState` 时附加 `topic_relevance`，把 `topic_score`、`uncertainty_score`、`priority_score`、`scorer_version`、`source` 和 `score_breakdown` 放进保存证据与 export package。
- 本轮继续补齐：WARC response record 会把 `topic_relevance` 映射为 `WebArchiver-Topic-Score`、`WebArchiver-Topic-Uncertainty`、`WebArchiver-Topic-Priority`、`WebArchiver-Topic-Scorer-Version` 和 `WebArchiver-Topic-Relevance-Source` 扩展 header；request record 不写页面相关性。
- 本轮继续补齐：搜索索引 rebuild 会读取 `TopicFrontierState`，在 `CaptureSearchDocument.indexed_fields_json.topic_relevance` 中记录 `topic_score`、`uncertainty_score`、`priority_score`、`scorer_version` 和 `source`，让 capture search 也带有 ACHE 式 relevance metadata。
- 本轮继续补齐：对照 Apache Lucene 的 analyzer / query parser / similarity / highlighter 边界后，search service 增加轻量 query analyzer 和多词 AND term matching；多词 query 可以跨 readable text 与 structured fields 命中同一 capture，例如 `solar battery` 可以由 readable text 命中 `solar`、structured field 命中 `battery`，排序仍通过 `rank_diagnostics` 暴露 field score 和 topic bonus。
- 本轮继续补齐：对照 Common Crawl 后，export package 的 `portable_formats` 增加 WAT/WET readiness descriptor，明确当前只描述派生 metadata/text corpus 的输入与未生成状态，不伪装成完整 WAT/WET 文件。
- 本轮继续补齐：对照 Trafilatura、Apache Tika、Mozilla Readability、jusText 和 readability-lxml 后，search indexing 的轻量 readable-text fallback 不再只去掉 script/style/title/nav/header/footer 等标签噪声；现在还会跳过 class/id/role/aria-label 中带 sidebar、related、comments、share、ad、promo 等高置信模板噪声 token 的块。这不是完整 Tika/parser backend 或 boilerplate removal，但比 raw HTML 更适合作为搜索和后续 AI 输入。索引会把 `webarchiver-readable-html-text-fallback` 和版本写入 `indexed_fields_json.readable_text_extraction`，为后续正式正文抽取器替换保留 lineage。
- 本轮继续补齐：借鉴 Mozilla Readability 的 `isProbablyReaderable()` 预检查后，`src/webarchiver/readable_text.py` 增加 `readability_signal`，记录 `is_probably_readable`、文本长度、段落数、内容块数、启发式分数、`template_noise_text_length` 和 `template_noise_ratio`；search reindex 会把它写入 `indexed_fields_json.readable_text_extraction.readability_signal`，供 search confidence 和后续 AI trial acceptance 质量门禁参考。
- 本轮继续补齐：对照 Mozilla Readability / readability-lxml 的 title / main body metadata 输出边界后，`readability_signal.derived_metadata` 会在可确定时保留 `document_title` 和跳过模板区域后的首个 `leading_heading`；这只是轻量标题候选证据，不是完整 article extraction。
- 本轮继续补齐：对照 Apache Tika 的 text + metadata extraction 边界后，`readability_signal.derived_metadata` 会在可确定时保留 `language`，从 HTML `lang`、`meta http-equiv=content-language`、`meta name=language` / `dc.language` 和 `og:locale` 中保守提取语言标签；对照 Dragnet 的 block-level content/non-content classification 后，`readability_signal.useful_text_signature` 会记录 `profile=dragnet-inspired-readable-content-signature-v1`、`algorithm=sha256`、`source=readable_text_preview`、normalized readable text length 和 digest，用于 compact useful-content evidence；`READABLE_TEXT_EXTRACTION_DESCRIPTOR.version` 升级为 `2026-05-20.1`，用于区分新增 language metadata、readable-content signature 与 near-duplicate readable-text fingerprint 的 fallback evidence。
- 本轮继续补齐：对照 Charikar 的 SimHash 思路和 Manku / Jain / Das Sarma 的 Detecting Near-Duplicates for Web Crawling 后，`readability_signal.near_duplicate_signature` 会记录 `profile=simhash-inspired-readable-near-duplicate-signature-v1`、`algorithm=simhash64-token-frequency`、`fingerprint_hex`、token counts 和 limitations `near_duplicate_evidence_only` / `not_deduplication_decision`。indexed search result 会把该 fingerprint 作为 evidence 暴露，便于 operator 或后续 topic/frontier 学习判断轻微改写正文是否接近重复；当前不会自动 dedupe，`GET /api/search?deduplicate=true` 仍只优先使用 exact `useful_text_signature.digest`。测试：`test_readability_signal_includes_compact_near_duplicate_signature`、`test_search_captures_exposes_near_duplicate_signature_as_evidence_only`。
- 本轮继续补齐：indexed search result 现在会把 `derived_metadata.language` 暴露为顶层 `language` 字段；`GET /api/search?include_facets=true` 也会返回 `facets.language` 和 `facets.readability_status`，让 operator 可以按语言探索归档搜索结果；`GET /api/search?language=en-US` 会把 `SearchFilters.language` 应用于 indexed `derived_metadata.language`，按大小写不敏感匹配过滤结果。fallback 搜索没有 indexed readable-text metadata 时会在 language facet 中计为 `unknown`，并且不会伪造语言过滤命中。本轮还把 indexed `readability_signal.is_probably_readable` 派生为 `readability_status`，在 search result、facet 和 `GET /api/search?readability_status=probably_readable` 过滤器中暴露，同时保留 `readability_score` 和 `template_noise_ratio`；`GET /api/search?max_template_noise_ratio=0.25` 会按 indexed `readability_signal.template_noise_ratio` 设置模板噪声上限，`GET /api/search?min_readability_score=100` 会按 indexed `readability_signal.score` 设置可读性分数下限，让 operator 能把只抓到模板噪声或正文证据过弱的结果从 archive search 中分离出来。
- 本轮继续补齐：`GET /api/search?deduplicate=true` 在 indexed result 带有 `useful_text_signature.digest` 时优先用 normalized readable text digest 分组；只有缺少正文指纹时才回退到 raw artifact `content_hash`。这使模板、导航或页脚发生变化但正文相同的 capture 可以在搜索结果中合并，同时保留原始 artifact hash 作为归档证据。
- 本轮继续补齐：新增 OpenSearch 外部调研记录，用 `bool.filter` 和 facets / aggregations 作为 Search API 的边界参考；当前 `SearchFilters` 的语言、可读性和模板噪声条件都保持 filter-only 语义，不进入 `rank_diagnostics`，而 `include_facets=true` 仍是 bounded result-side facets，不是 OpenSearch 式索引侧 aggregations；API 会返回 `facets_metadata.source=result_side_bounded_items`、`aggregation_scope=returned_items` 和 `item_count` 说明聚合范围。`GET /api/search?include_plan=true` 会返回 `search_plan.profile=webarchiver-search-query-filter-plan-v1`，把 query text、active `SearchFilters`、`filters_affect_rank=false` 和 `field_weights_plus_topic_bonus` ranking source 分开暴露。后续若接入 dedicated search backend，`language`、`readability_status`、`capture_kind` 等字段应按 keyword/raw field 设计。
- 本轮继续补齐：对照 Lucene inverted index、Tantivy indexed/stored field 和 OpenSearch doc-values / aggregations 边界后，新增 `search.indexing.search_inverted_index_capacity_plan()` 与 `GET /api/search/index-capacity-plan`，输出 `lucene-tantivy-inspired-search-inverted-index-plan-v1`。该诊断按 `expected_document_count`、`average_unique_terms_per_document`、`expected_unique_term_count`、postings / term dictionary / bounded stored preview / doc-values 平均字节和 `shard_count` 估算十亿级 searchable capture index 的 postings、term dictionary、stored fields、doc values 和 per-shard sizing；limitations 包含 `capacity_plan_only`、`not_runtime_search_backend`、`not_lucene_index_writer`、`not_full_bm25_statistics`、`not_index_side_aggregation` 和 `not_raw_artifact_store`，避免把容量计划误报成 Lucene/Tantivy/OpenSearch runtime 或第二份 raw artifact store。
- 本轮继续补齐：对照 Lucene/Solr segment-based index 和 Tantivy merge policy 后，新增 `search.indexing.search_segment_merge_capacity_plan()` 与 `GET /api/search/segment-merge-plan`，输出 `lucene-tantivy-inspired-search-segment-merge-plan-v1`。该诊断把 future search index 建模为 `immutable_segments_with_background_merges`，按 `expected_document_count`、`flush_segment_document_count`、`max_merged_segment_document_count`、`merge_factor` 和 `shard_count` 估算 initial / target segments、merge levels、segment fanout 和 per-shard merge pressure；limitations 包含 `capacity_plan_only`、`not_runtime_search_backend`、`not_lucene_index_writer`、`not_tantivy_index_writer`、`not_merge_scheduler` 和 `not_raw_artifact_store`，避免把 segment capacity plan 误报成 Lucene/Tantivy writer 或 runtime merge scheduler。
- 本轮继续补齐：对照 jusText 的 paragraph / boilerplate ratio 方向后，generated-script benchmark quality metric `max_template_noise_ratio` 会读取 `readability_signal.template_noise_ratio`，让 successful trial 如果保留了过高比例的可见模板噪声也进入 `needs_review`。
- 本轮继续补齐：`portable_formats.wet.readable_text_extraction` 复用同一份 readable-text extractor descriptor，保证 WET readiness 和 search index 对正文派生来源的描述一致。
- 本轮继续补齐：对照 pywb Warcserver / CDX Server API 和 OutbackCDX 的 URL-time capture lookup 边界后，新增 `replay.memento.cdxj_lookup_key_evidence()` 与 `GET /api/replay/cdxj-lookup-key?url=...&datetime=...`，输出 `pywb-cdxj-inspired-replay-lookup-key-v1`。该诊断复用 TimeMap CDXJ 的最小 urlkey + timestamp 规则，返回 compact lookup key、`urlkey_hash_prefix` 和 `raw_url_persisted=false`；limitations 包含 `diagnostic_lookup_key_only`、`not_runtime_lookup`、`not_global_cdx_server`、`not_warc_record_locator` 和 `not_access_control_decision`，避免把 URL-time lookup key evidence 误报成实际查询执行、完整 pywb CDX Server API、OutbackCDX service、WACZ package index 或 access policy。测试：`test_cdxj_lookup_key_evidence_builds_compact_url_time_key_without_raw_url`、`test_replay_cdxj_lookup_key_route_returns_diagnostic_evidence`。
- 本轮继续补齐：对照 OpenWayback / OutbackCDX 的 URL-time lookup profile 边界后，新增 `GET /api/replay/lookup-profile`，输出 `openwayback-outbackcdx-inspired-replay-lookup-profile-v1`。该 profile 对单个 original URL 优先聚合 `replay_urlkey_capture_index` 中的 memento evidence，索引无命中时回退当前 capture 表扫描，并返回 `index_source` 标明 `persisted_urlkey_index` 或 `capture_table_scan`；payload 包含 `urlkey`、`urlkey_hash_prefix`、requested timestamp、capture count、capture kind counts、datetime range、nearest/latest memento 和对应 compact lookup key。持久索引命中时 limitations 包含 `persisted_urlkey_index_metadata_only`，fallback 时包含 `capture_table_scan_fallback`；两者都保留 `not_global_cdx_server`、`not_warc_record_locator`、`raw_url_not_returned` 和 `payload_bytes_not_returned`，避免把当前最小索引误报成全局 CDX 服务、WARC byte locator 或 payload dump。测试：`test_replay_lookup_profile_summarizes_url_time_lookup_without_payload_or_artifact_paths`、`test_replay_lookup_profile_prefers_persisted_urlkey_index_when_available`。
- 本轮继续补齐：对照 Memento TimeGate 和 pywb/OpenWayback operator 诊断后，新增 `GET /api/replay/timegate-preview?url=...&datetime=...`，输出 `memento-pywb-openwayback-inspired-replay-timegate-preview-v1`。该 profile 复用 TimeGate 的 nearest_datetime 选择逻辑，优先读取 `replay_urlkey_capture_index`，索引无命中时回退 capture 表扫描，并返回 `selected_memento`、`selection_policy`、`redirect_status_if_executed=302` 和 `execution_policy.redirect=false/read_only=true`。limitations 包含 `read_only_timegate_preview`、`not_redirect_response`、`not_global_cdx_server`、`not_warc_record_locator`、`raw_url_not_returned` 和 `payload_bytes_not_returned`，避免 operator 预览被误当成 redirect、payload dump 或访问控制判定。测试：`test_replay_timegate_preview_selects_nearest_memento_without_redirect_or_payload`、`test_replay_timegate_preview_prefers_persisted_urlkey_index_when_available`、`test_replay_timegate_preview_rejects_invalid_datetime`。

- 本轮继续补齐：对照 Lucene / Tantivy 的 distributed top-k 搜索执行边界后，新增 `GET /api/search/query-fanout-plan`，输出 `lucene-tantivy-inspired-search-query-fanout-plan-v1`。该 plan 按 `scatter_gather_shard_top_k_merge` 估算 searched shard fraction、per-shard candidate count、coordinator candidate count、top-k heap MiB 和 postings examined，并记录 `ranking=bm25_plus_field_weights_plus_topic_bonus`、`payload_fetch=selected_top_k_only`、`topic_or_time_partition_can_reduce_fanout` routing hint。limitations 包含 `capacity_plan_only`、`not_runtime_search_backend`、`not_distributed_query_executor`、`not_full_bm25_statistics`、`not_index_side_aggregation` 和 `not_payload_fetch_plan`，避免把 query fanout/top-k diagnostic 误报成 OpenSearch/Lucene runtime query executor 或 payload fetch plan。测试：`test_search_query_fanout_capacity_plan_estimates_top_k_merge_without_runtime_backend`、`test_search_query_fanout_plan_route_returns_diagnostic`、`test_search_query_fanout_plan_route_rejects_invalid_counts`。
- 本轮继续补齐：对照 Vespa / OpenSearch routing 和 metadata filter 边界后，新增 `search.indexing.search_routing_partition_capacity_plan()` 与 `GET /api/search/routing-partition-plan`，输出 `vespa-opensearch-inspired-search-routing-partition-plan-v1`。该 plan 用 `metadata_partition_pruning_before_scatter_gather` 估算 topic/time/language partition filters 能把 baseline searched shards 降到多少 selected shards，并暴露 `partition_filters`、`routing_keys`、`estimated_searched_shard_count`、`estimated_shard_reduction_fraction` 和 execution boundaries。limitations 包含 `capacity_plan_only`、`not_runtime_search_backend`、`not_distributed_query_executor`、`not_cluster_routing_table`、`not_index_side_aggregation`、`not_payload_fetch_plan` 和 `raw_urls_not_returned`，避免把 routing partition diagnostic 误报成 Vespa/OpenSearch cluster routing table 或 runtime query executor。测试：`test_search_routing_partition_capacity_plan_estimates_filter_pruning_without_executor`、`test_search_routing_partition_plan_route_returns_diagnostic`、`test_search_routing_partition_plan_route_rejects_invalid_counts`。
- 本轮继续补齐：对照 ReplayWeb.page 的 WACZ/on-demand replay 和 pywb Rewriter/Warcserver 分层后，新增 `GET /api/replay/{capture_kind}/{capture_id}/readiness-profile`，输出 `replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1`。该 profile 从 `build_capture_export_package()` 和 URI-M headers 聚合单 capture replay readiness：original URL hash prefix、Memento header readiness、replay QA status/failure count、rewrite mode counts、dependency checked/archived/missing counts、WARC/WACZ status 和 WACZ component status counts；limitations 包含 `compact_profile_only`、`single_capture_only`、`not_full_browser_replay`、`not_full_wacz_schema_validation`、`not_access_control_decision`、`raw_url_not_returned`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，避免把 compact readiness evidence 误报成 service worker replay runtime、完整 WACZ schema validation、artifact locator 或 access-control decision。测试：`test_replay_readiness_profile_summarizes_uri_m_replay_without_payload_urls_or_artifact_paths`。
- 本轮继续补齐：对照 pywb CDX Server API 和 OutbackCDX 的 CDX/CDXJ lookup 边界后，新增 `replay_urlkey_capture_index` 最小持久索引表和迁移 0036。该表使用 `urlkey_hash_prefix + urlkey + timestamp + capture_kind + capture_id` 作为热查询 key，保存 capture kind/id、capture datetime、可选 URL id、HTTP status、mime 和 digest，不保存 raw URL 或 payload；`ArchiveService.capture_url()`、`ArchiveService.capture_url_with_script()` 和 frontier 成功 attempt 会调用同一 upsert helper；`GET /api/replay/timemap`、`/timegate`、`/lookup-profile` 和 `/temporal-coverage-profile` 会优先读该索引，索引无命中才回退 capture 表扫描。`replay.memento.replay_urlkey_index_plan()` 与 `GET /api/replay/urlkey-index-plan` 现在继续输出 `pywb-outbackcdx-inspired-replay-urlkey-index-plan-v1`，用于十亿 URL / 千亿 capture 的 capture-index 与 future latest-pointer sizing；URL key canonicalization 统一为 `scheduler.url_identity.surt_canonical_key`，CDXJ、WACZ 和 replay lookup 共享 IDN punycode、非默认端口、query 排序和 common tracking/session param dropper，同时保留内部 `canonical_frontier_key()` frontier identity，避免 duplicate hash 回填。limitations 包含 `capacity_plan_only`、`minimal_persisted_index_exists`、`not_latest_pointer_index`、`not_global_cdx_server`、`not_warc_record_locator_source_of_truth`、`not_access_control_decision` 和 `surt_lookup_key_runtime`，避免把最小持久索引或容量计划误报成完整 CDX 服务、latest-pointer store 或 WARC byte locator 真相源。测试：`test_replay_urlkey_capture_index_table_columns_and_indexes`、`test_replay_urlkey_index_timemap_entries_query_by_canonical_urlkey`、`test_replay_timemap_prefers_persisted_urlkey_index_when_available`、`test_replay_timegate_prefers_persisted_urlkey_index_when_available`。
- 本轮继续补齐：对照 pywb write-time CDXJ indexing 与 OutbackCDX capture index 运维边界后，新增 `replay_urlkey_index_coverage_profile()` 和 `GET /api/replay/urlkey-index-coverage-profile?limit=100`，输出 `outbackcdx-pywb-inspired-replay-urlkey-index-coverage-profile-v1`。profile 用 bounded recent capture sample 和 bounded recent `replay_urlkey_capture_index` sample 计算 `coverage_status`、`coverage_status_counts`、`coverage_rates`、`freshness.index_lag_seconds` 和 compact `capture_profiles`，区分 `missing_index_row`、`stale_index_metadata` 和 `indexed_current`。limitations 包含 `read_only_coverage_profile`、`bounded_recent_capture_sample`、`bounded_recent_index_sample`、`not_full_index_scan`、`not_index_repair_job`、`not_global_cdx_server`、`not_warc_record_locator`、`not_payload_validation`、`raw_url_not_returned`、`artifact_paths_not_returned` 和 `payload_bytes_not_returned`，因此它只是 metadata-only coverage observability，不修复索引、不读取 artifact payload、不暴露 raw URL。测试：`test_replay_urlkey_index_coverage_profile_samples_recent_captures_without_raw_urls`、`test_replay_urlkey_index_coverage_profile_route_delegates_limit`。
- 本轮继续补齐：frontier attempt success result 会记录 `discovered_count` 和 `saved_information_summary`；run-next result、decision audit 和 attempt result 都能看到脚本发现了多少链接、结构化字段数量、保存记录数量和写入表名。对照 IRLbot: Scaling to 6 Billion Pages and Beyond 后，本轮再补 `discovery_fanout_summary.profile=irlbot-inspired-discovery-fanout-v1`，把 `discovered_count`、`preview_count`、`preview_truncated`、`fanout_bucket` 和 `raw_url_list_persisted=false` 作为 compact fanout pressure evidence 写入 run-next result、attempt result 和 decision audit result；它保留 limitations `count_only`、`not_spam_classifier` 和 `not_durable_request_queue`，不把脚本返回的 raw discovered URL list 持久化为 attempt / audit JSON。测试：`test_run_next_records_compact_discovery_fanout_summary_without_raw_urls`。

## 6. 下一阶段 Frontier 调度成熟化目标

下一阶段建议命名为：

> Frontier 调度成熟化

目标一句话：

> 把当前单 topic frontier 从“可选下一条 URL 的运行逻辑”升级为“可恢复、可审计、可学习、可自动生效但可复审的调度控制面”。

### 6.1 必须建立的核心对象

#### `crawl_job`

表示一次爬取运行、一个主题任务、一个策略批次或一次持续 crawl 会话。

应记录：

- job id
- topic / objective
- seed set
- frontier strategy version
- scorer version
- policy snapshot
- start / pause / resume / finish 时间
- stop reason
- crawl budget
- operator supplied constraints

#### `frontier_attempt`

表示一次 URL 被调度、执行和反馈的事实。

应记录：

- crawl job id
- url id
- topic frontier state id
- selected priority
- selected score
- decision reason
- host budget snapshot
- lease id
- execution result
- claim/update stage evidence
- discovered link count
- topic yield
- saved information summary
- error / retry / suppression result

#### `host_budget_state`

表示 host/domain 级别的预算、冷却、健康和公平性。

应记录：

- host key
- current status
- cooldown until
- recent success/failure
- rolling latency
- rolling yield
- in-flight count
- allowed concurrency
- backoff reason
- last policy update source

#### `frontier_learning_event`

表示自动学习、人工审查、再次审查、参数变更和评分版本变化。

应记录：

- event type
- source：auto / human / script / evaluation
- reviewed flag
- supersedes / relates-to
- before / after value
- affected scorer version or policy version
- evidence references
- effective time
- review time

### 6.2 调度策略要显式化

下一阶段不应把策略继续写散在 selection 逻辑里。至少应让下列策略成为可命名、可记录、可测试对象：

- best-first by topic score
- breadth-first within depth bound
- host fairness
- revisit by freshness
- retry with backoff
- uncertainty sampling
- trap suppression
- branch yield exploitation
- exploration/exploitation balance

每一次 URL 被选中，都应能回答：

- 为什么选它？
- 为什么不是另一个候选？
- 当时使用的 scorer 和 policy 是哪个版本？
- 这次选择最后带来了多少有效信息？

### 6.3 自动生效与复审机制

Frontier 学习结果允许自动生效，但需要满足记录要求。

自动生效对象：

- link priority score
- topic score adjustment
- uncertainty score
- host quality score
- branch yield score
- retry/revisit interval
- trap penalty
- crawl budget weight

需要强审查对象：

- 新脚本
- 新 route package
- 新 DDL
- capability policy 扩权
- browser-first 默认策略
- 对外部系统产生副作用的动作

记录规则：

- 自动生效前后都要保留事件。
- 未审查事件不阻塞低风险参数使用。
- 后续人工审查可以接受、驳回、修正或标记为过期。
- 已审查事件可以再次审查，形成新的 review event。
- 不覆盖历史，只追加事件。

## 7. AI 生成脚本与保存策略的后续方向

虽然下一阶段优先 Frontier，但本轮已明确 AI 生成脚本的保存职责。

### 7.1 脚本决定保存形态

AI 生成脚本可以选择：

- 保存完整 response artifact。
- 保存正文清洗结果。
- 保存截图或 PDF。
- 保存结构化字段。
- 建立站点专用表。
- 只保存必要证明材料和结构化结果。
- 同时保存多个层次的产物。

平台需要提供：

- 受控 schema / table creation helper。
- DDL simulate / trial / gate。
- 表结构和脚本版本绑定。
- 每次写入的来源脚本版本。
- 可追踪的数据 lineage。
- 回滚或弃用脚本版本后的数据解释方式。

### 7.2 保存系统不再假设统一 artifact 优先

后续文档和实现需要避免一个误区：

- 不是所有页面都必须先完整保存再抽取。
- 也不是所有站点都必须进入统一通用表。
- 有用信息的定义由目标主题、站点类型、脚本策略和审查反馈共同决定。

但平台仍应鼓励脚本在必要时保存足够证据，原因是：

- 方便审计。
- 方便重新抽取。
- 方便解释结构化结果来源。
- 方便验证 AI 脚本是否误删了关键信息。

## 8. 文档需要随之修正的旧假设

以下旧假设应视为已过期或需要改写：

- “原始响应默认要保留”应改为“平台支持原始响应保存，但是否保存由脚本策略决定”。
- “提取失败不能污染原始证据”应改为“脚本保存的证据和结构化结果都必须有版本、来源和审计记录；如果脚本选择保存原始证据，则结构化抽取失败不能改写原始证据”。
- “学习始终经过 regenerate spec -> trial -> review -> promote”应改为“低风险调度学习可以自动生效，高风险执行逻辑仍需 trial/review/promotion”。
- “主线 1 优先补齐 WACZ/export”应推后到 Frontier 调度成熟化之后。

## 9. 建议的近期文档/实现顺序

以下是本轮重新审查后的状态化顺序，不再保留已完成事项作为“下一步”：

1. 已完成：更新 `docs/requirements-and-framework.md`、`docs/open-questions.md` 等主文档中 artifact、AI 脚本保存、Frontier 与学习闭环的目标描述。
2. 已完成：为 Frontier 调度成熟化写正式 implementation plan。
3. 已完成：实现 crawl job / frontier attempt / host budget state / learning event 的最小数据库模型和迁移。
4. 已完成：给 `FrontierRunner` 增加 job-aware selection、attempt recording、host budget in-flight control 和 stale lease reclaim。
5. 已完成：把 topic review、自动 scorer 更新、人工复审统一落到 append-only learning event 的 v1 路径。
6. 本轮补齐：host budget operator policy 中的 `status` / `cooldown_until` 已从可写字段变成 `run_next()` 的真实调度约束。
7. 本轮补齐：frontier projection 已动态读取 active `TopicScorerVersion`，并记录 scorer version 被哪次 frontier decision 使用。
8. 本轮补齐：把 frontier strategy 从裸字符串抽成可审计的版本化 descriptor。
9. 本轮补齐：把 rolling yield 接入 host budget effective concurrency，而不是只保留字段和人工 policy。
10. 已完成：继续把 active scorer version 接入 baseline script observation scoring、training export 默认 scorer version 等剩余 call site。
11. 本轮补齐：run-next 成功路径记录 execution latency，并滚动更新 host budget `rolling_latency_ms`。
12. 本轮补齐：让 rolling latency 反向影响 effective concurrency。
13. 本轮补齐：让慢成功 latency 写入 host budget cooldown。
14. 本轮补齐：把 pacing 阈值放进 frontier strategy descriptor 和 audit/policy snapshot。
15. 本轮补齐：把 host 级 branch yield metric 同步到 host budget `rolling_yield_score`，作为 pacing 的学习来源。
16. 本轮补齐：让极低 rolling yield 写入 host budget cooldown。
17. 本轮补齐：把 frontier strategy 做成数据库一等对象，并让 run-next 消费 active descriptor。
18. 本轮补齐：为 frontier strategy 增加 activation API / review event。
19. 本轮补齐：把 DOM context 负向 evidence 接入 topic link scorer；`boilerplate_region_penalty` 会降低 `nav`、`aside`、`sidebar`、`related`、`comment` 等模板区域链接的 topic hit prediction。
20. 本轮补齐：对照 Apache Lucene，把 indexed search 从整段 substring 匹配推进到 lightweight query analyzer；多词 query 可以跨 indexed fields 命中，纯标点 query 不会 match-all。
21. 本轮补齐：对照 WACZ 1.1.1，把 `portable_formats.wacz.component_descriptors` 补成 WARC records、CDXJ index、pages manifest、datapackage manifest 和 datapackage digest 五个可审计组件。
22. 本轮补齐：实际 `.wacz` 的 `indexes/index.cdxj` 会写入 response WARC record `offset` 和 record byte `length`，让单 capture package 具备最小 replay locator。
23. 本轮补齐：为 frontier strategy 支持多策略比较和回放评估；`POST /api/frontier/strategy-comparison` 可以一次提交多个 candidate descriptor，复用现有 scorecard、shadow replay 和 bounded candidate snapshot replay 证据，按 eligible-first 和 topic / capture / discovery / low-noise search yield 加权分数排序，并返回 recommended strategy。该接口只做离线比较与推荐，不自动激活策略；实际切换仍必须经过 strategy activation gate。
24. 再回头设计 Generated Spec v1，让 AI 生成脚本的保存决策、DDL 和结构化表建立进入治理链路。

## 10. 当前结论

WebArchiver 的竞争力不在于单独复制 Wayback、Google crawler 或 LLM scraper，而在于把三件事接起来：

- 可治理的站点特化保存。
- 主题感知、可学习、可恢复的 Frontier。
- AI 生成并持续改进脚本，但所有自动行为都有记录，所有高风险行为有治理。

下一阶段应明确聚焦 Frontier 调度成熟化。它是三条主线中最先需要补硬的中层能力，也是后续保存质量和 AI 学习质量的共同基础。

## 11. 2026-05-18 第二轮改进记录

### 11.1 新增外部项目研究

本轮新增 Diffbot 和 Playwright 研究文档：

- **Diffbot** (`docs/external-project-research/diffbot/README.md`)
  - AI 驱动的零配置网页提取，基于 ML 的页面分类 + 字段提取
  - 核心洞察：每个提取字段带 confidence + provenance 是强大的治理原语
  - 应用方向：`extraction_schema` 应增加字段级置信度和来源追踪；实现页面类型分类器引导 schema 选择
  - 实体解析 + 持久 URI 可跨爬取追踪内容变化

- **Playwright** (`docs/external-project-research/playwright/README.md`)
  - 跨浏览器自动化框架（Chromium/Firefox/WebKit），~88,900 GitHub stars
  - 核心洞察：语义化 locator（基于 accessibility tree）比 CSS 选择器更持久、可审计
  - 应用方向：AI 生成的浏览器动作应使用语义化 locator；auto-waiting 应为默认行为；trace-based 审计适合证据层
  - 网络拦截 `route()` 适合归档代理抓取和声明式 capture policy 执行

2026-05-19 继续对照后，新增下一轮高价值补充候选，但尚未为每个候选建立完整单项目文档：

- **warcprox**：把 browser driver 与代理侧 WARC revisit decision 解耦，补 revisit/dedupe、digest validation、capture statistics 和 archive proxy capture 边界；本项目当前仍明确记录 `warcprox_not_configured`。
- **OpenWayback**：补生产 Wayback access stack 中 URL-time lookup、CDX access、replay rewrite、calendar/timeline UX 和 access control 的边界。
- **SolrWayback**：补 WARC-derived search index、facets、screenshots/images/links search，以及 archive-native search 跳转到 replay 的产品路径。
- **BUbiNG**：补 web-scale frontier、per-host politeness queues、URL normalization、DNS/fetch 分离、distributed crawling 和 crawl trap resistance。
- **IRLbot**：补 large-scale crawler 的 high-fanout / spam / trap pressure 视角；本轮已新增单项目研究文档，并把启发收敛到 `discovery_fanout_summary.profile=irlbot-inspired-discovery-fanout-v1`，在 attempt / audit JSON 中只记录 compact count/bucket evidence，不持久化 raw URL list。
- **Hyphe**：补 human-in-the-loop web corpus building、crawl memory、page/domain classification 和 crawl expansion review，适合对照主题边界审查。本轮已新增单项目研究文档，并把启发收敛到 scorer version 的人工复审视图：topic boundary / crawl expansion review 需要 operator 快速看到某个 candidate scorer 的样本量、激活原因、false positive regression 和 parameter drift。
- **Vespa**：补 feature logging、ranking profiles、judgments、model/version deployment 和 online evaluation，适合把 topic scorer 从静态启发式推进为可运维 ranking system。本轮已新增单项目研究文档，并让 scorer version serialization 增加 `model_ops_summary`，在保留完整 `evaluation_report` 的同时暴露 status、base version、example count、activation decision、false positive regression 和 parameter drift。
- **Guardrails AI**：补 schema-constrained generation、validator composition、validation failure repair/re-ask loop 和 generated structured output promotion gate。本轮已先在 `GeneratedSpecV1` 增加 validation feedback helper，让失败路径能产出可回传模型的 path/message/repair instructions；`ClaudeProvider.generate_spec()` 的 invalid spec 错误现在会包含这些 path/message/repair instructions，避免只暴露第一条 Pydantic error；`LLMProviderOutputError.feedback` 和 `/api/generated-scripts` 的 502 `detail.feedback` 会保留结构化 feedback，便于前端或后续 retry loop 直接消费。
- **Robot Framework Browser**：补 reviewable browser-action DSL、locator artifacts、replayable step plans、screenshots/traces failure evidence。本轮已先让 generated script 模板保留 `generated_spec_browser_action_plan`，便于 trial/review 看到 AI 生成的动作计划。

### 11.2 Frontier 可扩展性重构

**问题**：`_candidate_rows()` 不能让 bounded candidate batch 被已知 suppressed / terminal / waiting rows 消耗，否则十亿级 URL 下会把可执行候选隐藏在批次边界之后。

**解决方案**：execution-filtered projection + diagnostic projection 分离
- `project_frontier(include_suppressed=false)` 会把 execution mode 传给 `_candidate_rows()`；数据库侧先过滤 deleted URL、banned / paused domain（`NULL` status 仍按 active 处理）、future `ApexDomain.cooldown_until`、持久 `suppression_reason`、非 `queued` / `retry` / `revisit` 状态，以及未释放的 `TopicFrontierState.next_eligible_at`，再按 `topic_score DESC` + `url_id ASC` 取 bounded batch。`next_eligible_at` 由 `retry_after` / `revisit_after` 派生并通过 `ix_topic_frontier_states_status_next_eligible_priority` 索引，是 compact ready-row scan key；limitations 记为 `not_new_durable_queue`，它不是新的 durable request queue、worker lease 或 distributed frontier ownership。测试：`test_candidate_rows_prefilters_future_apex_cooldown_for_execution_batches`、`test_candidate_rows_prefilters_next_eligible_at_for_execution_batches`。
- `project_frontier(include_suppressed=true)` 继续保留 suppressed / terminal / waiting rows，供 `summary`、`status_flow_summary`、`frontier_queue_summary` 和 decision audit 解释使用。
- `next_decision()` 现在用 execution-filtered projection 选择 selected candidate，同时用 diagnostic projection 计算 blocked / suppressed counts、StormCrawler-style status flow 和 Heritrix-style queue summary，避免诊断证据与实际候选选择互相污染。
- `_candidate_rows_paginated()` 也保持同一 execution prefilter contract，为后续 keyset pagination / durable queue 切换保留一致边界；future apex cooldown prefilter 由 `test_candidate_rows_paginated_prefilters_future_apex_cooldown_for_execution_batches` 覆盖，compact ready-row prefilter 由 `test_candidate_rows_paginated_prefilters_next_eligible_at_for_execution_batches` 覆盖。
- 本轮继续补齐：对照 Frontera backend / queue boundary 后，新增 `GET /api/frontier/page` 和 `FrontierRunner.project_frontier_page()`，返回 `frontera-inspired-keyset-frontier-page-v1` diagnostic/export page；分页字段为 `after_url_id`、`limit`、`next_cursor`、`has_more` 和 `truncated`，每个 item 复用 decision item / `decision_rule_evidence`。该 page 使用 `Url.id` keyset 顺序，不按 live priority 排序，limitations 明确包含 `url_id_order_not_priority_order`、`bounded_page_only` 和 `not_live_selection_order`，所以不能被当成 `run_next()` 的 priority live selection queue。测试：`test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering`、`test_frontier_page_returns_keyset_projection_payload`。
- 本轮继续补齐：对照 UbiCrawler 后，`scheduler.url_identity.frontier_host_partition()` 可用 normalized host 的 SHA-256 prefix 生成 `ubicrawler-inspired-frontier-host-partition-v1` diagnostic partition evidence；`GET /api/frontier/page?partition_count=N` 会在 item 上返回 `frontier_partition.partition_id`、`partition_count` 和 `partition_key_hash_prefix`，用于 shard planning。limitations 明确包含 `modulo_partition_not_consistent_hash_ring`、`diagnostic_assignment_only` 和 `not_worker_lease`，避免把当前 modulo 分区误当成 membership-aware consistent hash ring 或 worker ownership。测试：`test_frontier_host_partition_is_stable_by_normalized_host`、`test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering`、`test_frontier_page_returns_keyset_projection_payload`。
- 本轮继续补齐：对照 UbiCrawler 的 agent membership 和 Rendezvous / highest random weight hashing 后，新增 `scheduler.url_identity.frontier_worker_assignment()`，输出 `ubicrawler-inspired-frontier-worker-assignment-v1` diagnostic worker assignment evidence；`GET /api/frontier/page?worker_ids=worker-a,worker-b&ring_version=...&replica_count=3` 会在 item 上返回 `assignment_algorithm=highest-random-weight`、`assigned_worker_id`、`worker_set_hash`、`ring_version`、`replica_count` 和 compact assignment score prefix。limitations 明确包含 `diagnostic_assignment_only`、`not_frontier_claim`、`not_worker_lease` 和 `no_failure_detector`，避免把 membership-aware diagnostic assignment 误当成 live worker claim、lease 或 failure detector。测试：`test_frontier_worker_assignment_uses_membership_aware_host_assignment`、`test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering`、`test_frontier_page_returns_keyset_projection_payload`。
- 本轮继续补齐：对照 Rendezvous hashing、Jump Consistent Hash 和 Maglev 后，新增 `scheduler.url_identity.frontier_worker_rebalance_plan()` 和 `GET /api/frontier/worker-rebalance-plan`，基于 bounded runtime projection 比较 current / next worker set 的 HRW host owner，返回 `rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1`、ring version、worker set hash、added / removed worker、moved host / URL count、movement rate、per-worker delta 和 bounded moved-host hash samples。sample list 暴露 `moved_host_sample_limit`、`moved_host_sample_count` 和 `moved_host_samples_truncated`。limitations 明确包含 `sample_only`、`not_frontier_claim`、`not_worker_lease` 和 `no_failure_detector`，响应不返回 raw URL / raw host，避免把 worker membership churn estimate 误当成真实 worker lease 或 failure detector。测试：`test_frontier_worker_rebalance_plan_summarizes_membership_churn_without_raw_urls`、`test_frontier_worker_rebalance_plan_marks_moved_host_samples_truncated`、`test_frontier_worker_rebalance_plan_uses_bounded_projection_without_raw_urls`、`test_frontier_worker_rebalance_plan_route_delegates_to_runner`。
- 本轮继续补齐：对照 Mercator 后，`scheduler.url_identity.mercator_host_locality_key()` 会用 normalized host 的 SHA-256 prefix 拼接 canonical URL SHA-256 suffix，生成 `mercator-inspired-host-locality-url-key-v1` host-locality identity evidence；`GET /api/frontier/page?include_locality_key=true` 会在 item 上返回 `frontier_locality_key.host_hash_prefix` 和 `frontier_locality_key.locality_key`，用于 future disk-backed URL-seen / shard scan 设计前的 bounded diagnostic evidence。limitations 明确包含 `not_url_seen_store`、`not_content_seen_fingerprint` 和 `diagnostic_identity_only`，避免把当前 identity helper 误当成 Mercator URL-seen store、content-seen table 或 front/back queue frontier。测试：`test_mercator_host_locality_key_groups_by_normalized_host_with_full_url_suffix`、`test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering`、`test_frontier_page_returns_keyset_projection_payload`。
- 本轮继续补齐：对照 Bigtable / HBase / Cassandra ready-row layout 后，新增 `scheduler.url_identity.frontier_ready_row_key()`；`GET /api/frontier/page?include_ready_key=true&ready_bucket_seconds=300` 会在 item 上返回 `frontier_ready_row_key.profile=cassandra-rocksdb-inspired-frontier-ready-row-key-v1`，用 `storage_model=compact_hot_queue_ready_row` 暴露 `partition_key.shard_id`、`partition_key.ready_bucket`、`clustering_key.next_eligible_at_ms`、`priority_desc`、`url_id` 和 compact `value_shape`，把 current runtime projection 映射到 future hot queue ready-row key。limitations 明确包含 `diagnostic_key_only`、`not_new_durable_queue`、`not_runtime_storage_engine`、`not_worker_lease` 和 `not_raw_url_store`，避免把当前 evidence 误当成 durable queue、runtime storage engine、worker lease 或 raw URL hot store。测试：`test_frontier_ready_row_key_compacts_ready_queue_identity_without_raw_url`、`test_project_frontier_page_returns_keyset_diagnostic_page_without_priority_reordering`、`test_frontier_page_returns_keyset_projection_payload`。
- 这仍不是完整 distributed frontier queue、front/back queue 或 full candidate-set replay；它只是把当前 runtime projection 的 bounded candidate source 从“诊断列表”拆出一条更适合执行选择的数据库侧预过滤路径。

### 11.3 搜索引擎升级 (tsvector/GIN)

**问题**：`CaptureSearchDocument.document.ilike(f"%{term}%")` 是 O(n) 全表扫描。

**解决方案**：PostgreSQL 全文搜索
- 新增 `search_vector` 列（TSVECTOR + GIN 索引）
- 索引时使用 `to_tsvector('english', ...)` 填充
- 查询时使用 `plainto_tsquery` + `@@` 操作符 + `ts_rank` 排序
- ILIKE 路径保留为回退，确保迁移期间零停机

### 11.4 LLM 提供者健壮性

**问题**：单次 API 调用无重试，默认超时仅 20 秒。

**解决方案**：
- 指数退避重试：最多 3 次，base delay 1s，max delay 30s，带 jitter
- 可重试错误：429（rate limit）、5xx、timeout、connection
- 自适应超时：page_summary 20s、site_profile 30s、generate/generate_spec 60s
- 断路器模式：5 次连续失败后进入 open 状态 60 秒，允许探测恢复

### 11.5 自适应限速 (AutoThrottle)

**问题**：粗粒度域名冷却，缺少按主机延迟动态调整。

**解决方案**：Scrapy AutoThrottle 式自适应限速
- 新增 pacing_policy 参数：`autothrottle_enabled`、`autothrottle_target_latency_ms`、`autothrottle_max_concurrency`、`autothrottle_min/max_delay_ms`
- `HostBudgetState` 新增 `adaptive_delay_ms`、`target_latency_ms` 列
- 每次成功请求后：延迟低于目标则增加并发，高于则减少
- 自适应延迟 = `min_delay × (rolling_latency / target_latency)`

### 11.6 内容签名变化检测 + 自适应重访

**问题**：无法判断页面是否变化，所有重访使用固定间隔。

**解决方案**：
- 利用已有的 `TopicFrontierState.last_content_signature` 字段
- 成功抓取后对比新旧 content hash（优先用 `content_hash`，回退用 `structured_fields` 的 SHA-256）
- 内容未变：升级重访间隔（rapid→normal→slow→rare）
- 内容已变：降级重访间隔（rare→slow→normal→rapid）
- 实现了 Nutch `AdaptiveFetchSchedule` 的核心逻辑

### 11.7 遗留问题修复

修复了多个测试文件中与源码不同步的版本字符串和 `template_noise_policy` 值。

## 12. 2026-05-20 第三轮改进记录

第三轮目标：把外部项目研究目录扩到覆盖 Postgres 原生扩展、跨机器 worker fabric、PSL-aware URL canonicalization 和现代 LLM 抓取/检索，并先实现一个真正修复运行时 bug 的迭代（PSL apex extraction）。

### 12.1 新增 13 个外部项目研究

按 Postgres 原生扩展、跨进程 worker fabric、URL 规范化、现代 LLM 抓取与检索四组补齐：

- **Postgres 原生扩展**：`pgmq/`、`citus/`、`timescaledb/`、`pgvector/`。把 SQS 式 visibility-timeout 队列、水平分片 + colocation group、append 表冷热分层和向量近邻全部留在 Postgres 内部，是项目"保持 Postgres 优先"路线下唯一不需要换栈的扩展路径。
- **跨机器 worker / 协调**：`dramatiq/`、`nats-jetstream/`、`ray/`、`faust-streaming/`。覆盖 Python task queue + RateLimiter、跨区 stream + KV + work queue、跨机器 actor-per-host、Kafka stream + RocksDB-backed materialized table 四种 worker fabric 候选。
- **URL 规范化**：`surt/`、`tldextract/`。补 Sort-friendly URI Reordering Transform 与 Mozilla Public Suffix List；前者给 CDX 风格 host-locality lookup 定形，后者修正 `*.co.uk` / `*.github.io` 被错误折叠到一个 HostBudget 的 bug。
- **现代 LLM 抓取 / 检索**：`markitdown/`、`txtai/`、`colbert/`。补 LLM-friendly Markdown 统一表示、Postgres-friendly hybrid (BM25 + dense + metadata filter) 检索和 token-level MaxSim 重排。

`docs/external-project-research/README.md` 已注册全部 13 个新条目，并把它们写进 "总体结论" 三条主线的对照列表。

### 12.2 第三轮跨主线运行时缺口收敛

四个 sub-agent 审计后，对照 5A 完成度记录的剩余边界，本轮收敛出按主线的最高杠杆运行时缺口：

**主线 1（归档/回放）剩余缺口（按 leverage 降序）**

| Gap | 文件 | 影响 |
|-----|------|------|
| 已有基础 content-addressed artifact 保存和持久 payload digest index，但还没有引用计数/对象锁生命周期 | `src/webarchiver/shared_storage.py`、`src/webarchiver/application/payload_digest_index.py`、`capture_payload_digest_index`、`src/webarchiver/application/capture_manifest.py` | GET/POST artifact 已按 sha256/size 复用，revisit candidate lookup 已优先走 compact digest 索引；下一步是补齐引用计数、不可变对象策略和删除安全性 |
| 无 zstd / brotli body 压缩；`pending_network_responses.body_bytes` 在 Postgres `LargeBinary` 中 | `src/webarchiver/storage/local_backend.py`、`storage/s3_backend.py`、`src/webarchiver/db/models.py` `PendingNetworkResponse` | text/HTML/CSS/JS/JSON 典型 4-8x 压缩；当前 pending body 会膨胀 WAL |
| 无持久 CDXJ urlkey-time 索引；TimeMap / TimeGate 每次按 `final_url` 扫表 | `src/webarchiver/replay/memento.py`、`api/routes_replay.py` `_memento_captures_for_url` | URL-time lookup 在 10^11 capture 规模退化为分钟级 |
| 无多 capture WACZ builder | `src/webarchiver/application/capture_manifest.py` `build_capture_wacz` | 域 / 主题 / 时间窗 bulk export 不可用 |

**主线 2（调度/frontier）剩余缺口（按 leverage 降序）**

| Gap | 文件 | 影响 |
|-----|------|------|
| `FrontierRunner.run_next()` 已 ready-queue-first，后台维护也会周期性补热 ready queue；worker-bound claim-next 已按 active worker lease owned shards 缩小 scan，`frontier_worker_tick()` 已能续约 active/unexpired worker lease 并同步执行一次 shard-bound ready queue run-next；`BackgroundMaintenanceService.tick_frontier_worker()` 已支持静态 assignment 后台 loop，但请求路径仍保留 bounded sync + runtime projection fallback，且还没有分布式 worker daemon / leader election / 动态 shard ownership | `src/webarchiver/application/frontier.py`, `src/webarchiver/api/routes_frontier.py`, `src/webarchiver/api/background_maintenance.py` | 需要 leader election、动态后台 worker loop 和 exactly-once/idempotent commit 才能横向扩 fetch workers |
| 单行 ready-queue claim 和 claim-next 候选扫描已使用 `SELECT ... FOR UPDATE SKIP LOCKED`，claim-next 也已把 locked candidate row 交给共享 helper 避免 public re-query，但仍是 bounded scan + helper，不是数据库内单语句 dequeue / update | `src/webarchiver/application/frontier.py` | 高并发 worker 仍可能产生 at-least-once retry/skip 成本，需要 worker loop、visibility renewal 和 idempotent result commit 收敛 |
| 后台维护仍是 in-process loop，已覆盖 branch-yield recompute；stale scorer/drift 目前已有只读 maintenance profile，但尚未接入后台自动 learning tick，也没有 leader election | `src/webarchiver/api/background_maintenance.py` | PG advisory lock 已降低重复 tick；完整自动 topic-learning maintenance、leader election 和动态 worker ownership 仍未落地 |
| Apex 域名拆分 `host.split('.')[-2:]` 错误（`co.uk` / `github.io` 等公共后缀被合并到一个 HostBudget） | `src/webarchiver/domains.py:6-9`（已在本轮修复） | 公共后缀下租户被错合并 |
| 无 URL-seen Bloom filter 运行时（只有 capacity plan） | `frontier.py:82` `FRONTIER_URL_SEEN_OBSERVATION_PROFILE` | 千亿次 ingest 每次走 Postgres index probe |

**主线 3（AI 脚本/抽取）剩余缺口（按 leverage 降序）**

| Gap | 文件 | 影响 |
|-----|------|------|
| `repair-plan` 只产 telemetry，无 LLM 再次自动 reask | `src/webarchiver/api/routes_generated_scripts.py:108-110`、`application/generated_runs.py:1382-1462`、`ai/providers/claude.py:341-392` | "AI 持续变好" 的反馈环未闭合 |
| `ScriptValidationRuntime.validate_script_contract` 仅被测试调用，未接入 trial evaluation | `src/webarchiver/extract/runtime.py:11-26`、`ai/providers/claude.py:279-318` | 抽取成功 ≠ 字段实际命中；无法把失败字段反馈给 LLM |
| Generated Spec v1 仍编译回 legacy Python 模板，没有路径走 `RoutePackageService.create_package` | `src/webarchiver/ai/generated_spec.py:448-476`、`application/generated_workflow.py:65-86` | 跳过 trial 隔离 / DDL gate / promotion |
| `decide_browser_escalation()` 已接入 advisory / scorecard，但 trial 仍不会从 requests-only 自动升级 selective render | `src/webarchiver/runtime_capabilities.py:153-217`、`application/generated_workflow.py:500-548`、`application/generated_runs.py:1546-1594` | JS-heavy 站点需要人工 review 后再决定 selective-render rerun |
| DDL gate / structured table create 仅在 simulate 模式 | `src/webarchiver/structured_tables.py:137-167, 244-328`、`governance.py:74-96` | 站点专用结构化表不会真正落地 |
| SimHash near-duplicate fingerprint 收集但不参与存储跳过决策 | `src/webarchiver/readable_text.py:333-368`、`application/generated_runs.py:435-437, 477` | 模板噪声去重证据未变成存储节约 |
| 无 prompt caching / token usage tracking / per-call cost | `src/webarchiver/ai/providers/claude.py:341-392` | 每次 regenerate 都付完整 input 成本，无法封顶 |

### 12.3 第三轮已实现：PSL-aware apex extraction（迭代 1）

修复主线 2 的运行时 bug，让 `forum.example.co.uk` / `bar.github.io` / `api.s3.amazonaws.com` 等公共后缀下的 host 不再被错误折叠到一个 `HostBudgetState`：

- `pyproject.toml` 新增 `tldextract>=5.1,<6.0` 依赖。
- `src/webarchiver/scheduler/url_identity.py` 新增 `registered_domain(url)` 和 `apex_components(url)` helper，使用 `tldextract.TLDExtract(include_psl_private_domains=True, suffix_list_urls=...)`；`WEBARCHIVER_TLDEXTRACT_OFFLINE=true` 可关闭 PSL 网络刷新使行为完全确定。
- `src/webarchiver/domains.py` 的 `extract_apex_domain()` 与 `extract_domain_parts()` 委托给 PSL-aware helper，IP / `localhost` / 无 PSL 匹配 hostname 回退到 bare hostname；非 URL 字符串回退到空字符串。
- 本轮继续补齐：新增 `public_suffix_identity_profile()` 和 `GET /api/domains/public-suffix/identity-profile`，响应 `tldextract-inspired-public-suffix-identity-profile-v1`，把当前 `extractor`、`include_psl_private_domains`、`suffix_list_source`、`offline_mode`、`apex_storage_contract=apex_domains.apex_hostname=eTLD_plus_one_or_private_suffix_owner`、`full_domain_storage_contract=full_domains.subdomain=labels_above_apex_or_null`、`host_budget_contract=host_budget_and_frontier_grouping_use_apex_domain` 和 bounded sample profiles 暴露给 operator。`WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH` 可把 `tldextract.TLDExtract.suffix_list_urls` 固定到本地 pinned PSL snapshot；profile 会返回 `configured_snapshot_path_present`、`configured_snapshot_available` 和 `configured_snapshot_digest_prefix`，snapshot 可读时 `suffix_list_source=configured_local_snapshot`、`offline_mode=true`。sample profile 不返回 raw URL，只返回 host、registered domain、storage apex、subdomain 和 `fallback_to_bare_hostname`；limitations 明确 `read_only_identity_profile`、`not_psl_update_checker`、`not_domain_backfill_migration`、`not_runtime_budget_mutation` 和 `raw_urls_not_returned`，未配置 snapshot 时额外包含 `not_psl_snapshot_pin`。测试：`test_public_suffix_identity_profile_exposes_private_suffix_contract_without_raw_urls`、`test_public_suffix_identity_uses_configured_local_snapshot`、`test_public_suffix_identity_profile_route_delegates_to_identity_helper`。
- 新增 `tests/unit/test_public_suffix_apex.py`（20 个测试）覆盖：eTLD+1 提取、PSL private domain、IP / localhost 回退、subdomain 拆分、IDN、大小写归一化、空 / 非 URL 输入。所有 1748 个单元测试通过。

剩余 follow-up：

- 历史 `ApexDomain.apex_hostname` 行可能是旧 buggy 值；需要 follow-up data migration 重算并合并 duplicate apex（例如把所有 `co.uk` 误认 apex 重映射到正确 `*.co.uk` 子站点）。该迁移会触发 FK 重映射，应单独评审。
- `WEBARCHIVER_TLDEXTRACT_OFFLINE` 在生产部署应默认为 `true`；已支持 `WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH` 指向容器内 pinned PSL snapshot，但仓库仍没有内置完整 PSL 数据文件或自动更新检查。

### 12.4 第三轮已实现：SELECT FOR UPDATE SKIP LOCKED claim hardening（迭代 2）

把 `frontier_ready_queue` 的单行 claim 升级为原子 claim，让多 worker 安全竞争同一队列：

- `FrontierRunner.claim_frontier_ready_queue_item` 的 ready row SELECT 增加 `.with_for_update(skip_locked=True)`，对应 PostgreSQL 的 `SELECT ... FOR UPDATE SKIP LOCKED`（SQLite 兼容性下静默 no-op，便于测试环境）。
- `FrontierRunner.claim_next_frontier_ready_queue_item` 的候选 ready row scan 也增加 `.with_for_update(skip_locked=True)`，让多 worker claim-next 先在候选扫描阶段跳过已锁定热行，再把 locked candidate row 交给共享 locked candidate helper 创建 lease / attempt。
- claim-next 候选扫描也会使用 `SKIP LOCKED`，并且 locked candidate 进入共享 claim helper 前会重新校验当前 URL/domain/frontier state，拒绝已 stale 的 hot row。
- `cassandra-rocksdb-inspired-frontier-ready-queue-claim-v1` 的 `limitations` 移除 `not_skip_locked`；`claim-next` 包装的 `cassandra-rocksdb-inspired-frontier-ready-queue-claim-next-v1` 同样移除该 limitation，并记录 `locked_candidate_claim` 和 `not_single_sql_dequeue_update`。
- `tests/unit/test_frontier_runner.py` 增加 `test_claim_frontier_ready_queue_item_locks_ready_row_with_skip_locked_for_multi_worker_safety`、`test_claim_frontier_ready_queue_item_returns_none_when_skip_locked_returns_no_row`，并扩展 claim-next hot-key-order 测试断言候选扫描调用 `with_for_update(skip_locked=True)`；`_query_with_rows` mock 增加 `with_for_update.return_value` 让所有 frontier tests 可观察该调用。
- `run_next_from_frontier_ready_queue()` 会把单行 claim 的 `claim_locking_evidence.profile=postgres-skip-locked-ready-queue-claim-locking-v1` 透传到执行结果、attempt result 和 lease result；run-next limitations 不再保留过期的 `not_skip_locked`，改为 `not_single_sql_dequeue_update`，因为当前仍是 claim commit 后同步执行，而不是单 SQL dequeue/update 或 exactly-once worker side-effect commit。

剩余 follow-up：

- `claim_next_frontier_ready_queue_item` 当前仍 bounded fetch 多行后按顺序调用 locked candidate helper，未来 multi-worker 强压下应升级为单 SQL `SELECT ... FOR UPDATE SKIP LOCKED` + `UPDATE ... RETURNING`，把 claim、visibility timeout 和 row mutation 合一。
- `run_next()` 默认路径已切到 ready-queue-first；剩余工作是把 bounded sync / projection fallback 收敛到后台维护和 worker claim loop。

### 12.5 第三轮已实现：AI repair re-ask 循环（迭代 3）

闭合主线 3 的"AI 持续变好"反馈环：当生成的 Generated Spec 校验失败时，把结构化 validation errors 反馈给 LLM 让它自己修复，而不是直接报错给 operator：

- `ClaudeProvider.generate_spec(profile, samples, max_repair_attempts=N)` 现在支持自动 repair：第 N 次失败后再放弃；每次重试都把上次的 errors + repair_instructions 作为 `previous_attempt_validation_errors` 附加到 input_payload。
- 成功返回的 payload 包含 `repair_attempts: [{attempt, status, error_count, errors, repair_instructions}, ...]` 与 `repair_attempts_used` 计数；终态失败时 `LLMProviderOutputError.feedback` 携带同样字段，供 review。
- `max_repair_attempts=0`（默认）保持原行为：单次调用，校验失败立即抛出，feedback 不含 repair 字段。
- `GeneratedScriptWorkflow.create_and_optionally_trial` 新增 `max_repair_attempts` 参数；workflow 结果新增 `generated_spec_repair_attempts` / `generated_spec_repair_attempts_used`。
- `POST /api/generated-scripts` 新增 `max_repair_attempts` 字段（0-5 非负整数；超出范围 400）；不传或为 0 时走原路径，不影响现有 callers。
- 新测试：`test_claude_provider_generate_spec_retries_with_repair_feedback_when_validation_fails`、`test_claude_provider_generate_spec_raises_when_all_repair_attempts_fail`、`test_claude_provider_generate_spec_without_repair_preserves_default_no_retry`、`test_generated_workflow_forwards_max_repair_attempts_and_surfaces_repair_evidence`、`test_generated_workflow_rejects_negative_max_repair_attempts`。所有 1755 个单元测试通过。

剩余 follow-up：

- 仅 `generate_spec` 接入 repair 循环；`generate`（legacy template）与 `evaluate`（trial benchmark 反馈）尚未接入。后续把 evaluator 的 `acceptance.status in {needs_review, rejected}` 也喂回 LLM 是 C1 的剩余部分。
- 没有 prompt caching；每次 retry 都付完整 input cost。Anthropic SDK `cache_control` 接入是 C7 的剩余部分。
- repair_attempts evidence 已在后续迭代进入 compact run summary 与 repair-readiness scorecard 聚合；仍不保存 raw validation errors、raw evaluation feedback、raw URL、raw field value 或 raw prompt/completion。

### 12.6 第三轮已实现：后台 lifespan 守护（迭代 4）

把 stale lease reclaim 从"必须 operator hit API"升级为 FastAPI lifespan 中的后台 task；ready-row 单行 claim 的 SKIP LOCKED 原子锁定仍在 `FrontierRunner.claim_frontier_ready_queue_item()`，后台 maintenance tick 则通过可选 PostgreSQL advisory lock 降低多实例重复执行。随后同一后台服务也接入 ready queue bounded projection sync，让 hot queue 补热不再只依赖 operator endpoint 或 `run_next()` 冷队列兜底：

- 新增 `src/webarchiver/api/background_maintenance.py`：`BackgroundMaintenanceService` + `BackgroundMaintenanceConfig` + `maintenance_lifespan` async context manager + `build_default_background_maintenance_service()` factory。
- `BackgroundMaintenanceService.tick_lease_reclaim()` 每个 tick 创建 session、调用 `FrontierRunner.expire_stale_leases(db, limit=N)`，捕获异常并记录到 `last_error` 而不传播；session 必关闭。
- `BackgroundMaintenanceService.tick_ready_queue_sync()` 每个 tick 创建独立 session、调用 `FrontierRunner.sync_frontier_ready_queue(db, limit=N)`，同样捕获异常、记录 `last_error` 并关闭 session。
- `BackgroundMaintenanceService.tick_branch_yield_recompute()` 每个 tick 创建独立 session、调用 `TopicLearningService.recompute_branch_yield_metrics(db)`，刷新 active scorer version 的 source URL、host 和 path signature yield 聚合；异常会记录到 `background_maintenance.branch_yield_recompute.last_error`，不会传播到 background loop。
- `BackgroundMaintenanceService.tick_frontier_worker()` 可按静态 assignment 驱动同一 `FrontierRunner.frontier_worker_tick()` primitive；每个 assignment 使用独立 session，单个 assignment 抛错会 rollback/close 自己的 session、记录 `last_error` 并继续处理后续 assignment。
- 可选 `WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=true` 后，lease reclaim、ready queue sync、branch yield recompute 和每个 frontier worker assignment tick 会先用 PostgreSQL `pg_try_advisory_xact_lock` 抢 transaction-level advisory lock；branch yield recompute 的 key 是 `background-maintenance:branch-yield-recompute`，抢不到会跳过本 tick，并在 `/health` 的 `advisory_lock.skipped_count`、`advisory_lock.last_acquired` 和 `advisory_lock.last_key` 暴露状态。这只是多实例重复 tick 的轻量协调，不是 leader election、worker membership ownership 或 exactly-once worker runtime。
- `start()` / `stop()` 启动 / 取消 lease reclaim、ready queue sync、branch yield recompute，以及配置了 worker assignment 时的 frontier worker tick asyncio task；各自使用 `asyncio.wait_for(stop_event)` 让 shutdown 不阻塞。
- `create_app()` 注入 lifespan，并把 service 暴露在 `app.state.background_maintenance_service`；`/health` 端点附带 `background_maintenance.lease_reclaim`、`background_maintenance.ready_queue_sync`、`background_maintenance.branch_yield_recompute` 和 `background_maintenance.frontier_worker_tick` 状态快照，其中 worker tick 快照含 `assignment_count`；没有 assignment 时 `background_maintenance.frontier_worker_tick.status=disabled`，避免把未启动的 worker tick 子循环误报为 active；任一后台子任务 `last_error` 非空时，顶层返回 `status=degraded`。
- 配置：默认 `enabled=false`（测试和 CLI 默认安全），生产通过 `WEBARCHIVER_BACKGROUND_MAINTENANCE_ENABLED=true`、`WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=true`、`WEBARCHIVER_LEASE_RECLAIM_INTERVAL_SECONDS`（默认 5）、`WEBARCHIVER_LEASE_RECLAIM_BATCH_SIZE`（默认 100）、`WEBARCHIVER_READY_QUEUE_SYNC_INTERVAL_SECONDS`（默认 5）、`WEBARCHIVER_READY_QUEUE_SYNC_BATCH_SIZE`（默认 500）、`WEBARCHIVER_BRANCH_YIELD_RECOMPUTE_INTERVAL_SECONDS`（默认 60）、`WEBARCHIVER_FRONTIER_WORKER_TICK_INTERVAL_SECONDS`（默认 1）和 `WEBARCHIVER_FRONTIER_WORKER_TICK_ASSIGNMENTS=worker_id:shard_id:worker_lease_generation[:crawl_job_id]` 控制。
- `tests/unit/test_background_maintenance.py` 覆盖：lease reclaim tick、ready queue sync tick、branch yield recompute tick、frontier worker tick 静态 assignment、per-assignment session 隔离、transaction-level advisory lock skip / acquired / work failure release 语义、tick 吞异常、status_snapshot、disabled 时 start 不启动 task、enabled 时 loop 会 tick、lifespan helper 触发 start/stop。另有可选真实 PostgreSQL 验证：设置 `WEBARCHIVER_TEST_POSTGRES_URL=postgresql+psycopg://...` 后运行 `pytest tests/unit/test_background_maintenance.py -q -k transaction_scope_in_postgres`，会确认同一 advisory lock key 在 tick work session 运行期间抢不到、tick 结束后可重新抢到；未设置该变量时跳过。

剩余 follow-up：

- 当前已接入 lease reclaim、ready queue sync、branch yield recompute 和静态 frontier worker tick；stale scorer / drift 维护已先以 `GET /api/topic-review/scorer-maintenance-profile` 只读建议暴露。后续若要自动跑 learning maintenance，需要按独立 interval 接入同一服务，并仍保持 `auto_activate=false` 或明确人工 activation gate。
- 当前 worker tick loop 只驱动显式配置且已经 acquire 的 active/unexpired generation；它不会自动 acquire worker lease、rebalance shard 或执行 leader election。PG transaction-level advisory lock 已能降低多实例重复 tick，但完整 worker membership ownership / leader election / idempotent worker side-effect 仍是后续工作。

### 12.7 第三轮已实现：Per-field extraction validation 接入 trial（迭代 5）

让 AI repair re-ask loop（12.5）有可消费的字段级证据：trial 不再只看 capture 成功 / 失败，而是按声明的 `extraction_schema` 逐字段算 fill rate：

- `ClaudeProvider.evaluate(..., extraction_schema=...)` 新增可选参数；接收到时构建 `ScriptContract` + 调用 `ScriptValidationRuntime.validate_script_contract`，把 `ScriptValidationReport.model_dump()` 写入 `trial_result["script_validation_report"]`，并派生 `trial_result["failed_schema_fields"]`（fill rate < 0.6 的字段）。
- 缺少 `extraction_schema` 时行为完全不变（back-compat）；缺少 records 时仍输出 0% fill rate report，让 reviewer 看到"capture 成功但没保存任何字段"这种 silent regression。
- `GeneratedScriptWorkflow` 新增 `_extraction_schema_for_evaluation()` helper：优先从 `compiled_script_plan.template_hints.extraction_schema` 取，再从 `generated_spec.extraction_spec` 取，并把结果作为 `extraction_schema` 传给 evaluate。
- 新测试：`test_claude_provider_evaluate_with_extraction_schema_attaches_validation_report`、`test_claude_provider_evaluate_without_extraction_schema_does_not_attach_validation`、`test_claude_provider_evaluate_with_extraction_schema_handles_missing_records`。所有 1766 个单元测试通过。

### 12.8 第三轮已实现：Schema validation failures 触发 needs_review（迭代 6）

让 12.7 的字段级 fill rate 真正影响 acceptance 决策，而不只是 evidence：

- `_acceptance_status(*, total, successes, failures, schema_validation_failures=0)` 新增 `schema_validation_failures` 参数；当所有 trial capture 成功但有 trial 的 `failed_schema_fields` 非空时，返回 `{status: "needs_review", reason: "schema_validation_failures"}` 而不是 `accepted`。
- 缺少 schema validation evidence（即 `extraction_schema` 未传或所有字段 fill rate >= 0.6）时维持原 acceptance 决策。
- 新测试：`test_claude_provider_evaluate_schema_validation_failure_marks_acceptance_needs_review` 覆盖 capture 成功 + 字段缺失 → `needs_review`。所有 1767 个单元测试通过。

### 12.9 第三轮已实现：Browser escalation advisory（迭代 7）

把 `decide_browser_escalation()` 从死代码（agent 报告称 `grep -rn "decide_browser_escalation"` 零调用方）变成 reviewer 可消费的 advisory：

- `GeneratedScriptWorkflow.create_and_optionally_trial` 在 evaluate 之后增加 `_browser_escalation_recommendation()` 辅助：当 acceptance `needs_review` 且 reason `schema_validation_failures` 且 generation 是 `requests_only` runtime mode 时，构造 `signals={"rendered_content_required": True}` 调用 `decide_browser_escalation`，把结果写入 `result["browser_escalation_recommendation"]`。
- recommendation payload 用 profile `stagehand-browser-use-inspired-browser-escalation-recommendation-v1`，包含 `current_runtime_mode`、`recommended_runtime_mode`、`trigger`、`reasons` 和 `limitations: ["advisory_only", "not_automatic_trial_rerun", "not_runtime_browser_capability_grant"]`。
- 新测试：`test_generated_workflow_emits_browser_escalation_recommendation_when_requests_only_misses_schema_fields`、`test_generated_workflow_does_not_emit_browser_escalation_when_acceptance_is_accepted`。所有 1770 个单元测试通过。

### 12.10 第三轮已实现：Schema validation field summary in run scorecard（迭代 8）

把 12.7 的 trial-level `script_validation_report` 提升为 run-level compact summary，让 generated run 列表 / 详情可以一眼看出字段级 fill rate 与失败热点：

- 新增 `_serialize_schema_validation_field_summary(evaluation)`，walk trial results 把 `script_validation_report.field_fill_rate` 与 `failed_schema_fields` 聚合为 `per_field` (含 mean fill rate / trial count / failure count)、`validated_trial_count`、`trials_with_failed_fields`、`mean_average_fill_rate` 和 `failed_field_count`。
- 接入 `serialize_generated_script_run` 与 `serialize_generated_script_run_summary` 两处；缺少 validation report 时不输出该字段，保持 back-compat。
- Profile: `great-expectations-inspired-generated-schema-validation-field-summary-v1`，limitations: `summary_only` / `not_raw_validation_store` / `not_per_url_field_evidence` / `validation_runtime_threshold_0_6`。
- 新测试：`test_serialize_generated_script_run_includes_schema_validation_field_summary`、`test_serialize_generated_script_run_summary_includes_schema_validation_field_summary`、`test_serialize_generated_script_run_omits_schema_validation_summary_when_no_validation_evidence`。所有 1773 个单元测试通过。

### 12.11 第三轮已实现：generate_spec 接受 previous_evaluation_failures（迭代 9）

让 12.5 的 spec-validation repair loop 与 12.6/12.7 的 evaluation-failure evidence 连成线，operator 或后续 workflow-level retry loop 可以把 trial 失败的 schema 字段反馈进下一次 generate_spec：

- `ClaudeProvider.generate_spec(..., previous_evaluation_failures=[...])` 新增可选参数；非 list 输入会 raise `ValueError`，list 会作为 `previous_evaluation_failures` 进入 LLM input_payload，与 `previous_attempt_validation_errors`（spec-validation repair）平级但语义不同。
- 该参数允许 operator 在 evaluate 返回 `needs_review` 后手动 retrigger 时带上证据，也是后续完整 workflow-level repair cycle 的最小前置。
- 新测试：`test_claude_provider_generate_spec_passes_previous_evaluation_failures_into_input_payload`、`test_claude_provider_generate_spec_rejects_non_list_previous_evaluation_failures`。所有 1775 个单元测试通过。

### 12.12 第三轮已实现：build_evaluation_repair_feedback helper + workflow 自动暴露（迭代 10）

把 12.11 的 `previous_evaluation_failures` 参数喂养路径补齐：让 workflow 在 evaluate 之后自动把 trial-level validation evidence 转成 LLM-ready 的 compact feedback dict：

- 新增 `build_evaluation_repair_feedback(evaluation) -> dict | None` helper，walk `trial_results[*].script_validation_report` + `failed_schema_fields` + `benchmark_expectation.quality_expectations` + `benchmark_expectation.schema_field_expectations` + runtime failed trial evidence，输出 `failed_schema_fields` 列表（按失败次数降序）、`failed_schema_field_counts`、`failed_quality_metrics`、`failed_quality_metric_counts`、`quality_repair_hints`、`save_policy_repair_directives`、`failed_benchmark_schema_fields`、`failed_benchmark_schema_field_counts`、`benchmark_schema_repair_hints`、`runtime_failed_trial_count`、`runtime_failure_profiles`、benchmark confidence/provenance failure counts、`mean_average_fill_rate`、`acceptance_status/reason` 和一行可读 `summary`，profile 为 `guardrails-instructor-inspired-generated-evaluation-repair-feedback-v1`，limitations: `compact_feedback_only` / `not_raw_benchmark_expected_actual_values` / `not_raw_field_values` / `not_raw_urls` / `not_raw_error_text`；raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`，raw-like acceptance reason 会按 status 归并，避免高基数或敏感错误字符串进入 LLM feedback。
- 当 benchmark quality failure 命中 `require_probably_readable`、`min_readability_score`、`max_template_noise_ratio` 或 `expected_useful_text_digest` 时，feedback 会附加 `save_policy_repair_directives.profile=crawl4ai-readability-inspired-generated-save-policy-repair-v1`，把失败 metric 转成 compact save-policy、selector strategy 和 browser escalation directives：偏向 `article` / `main` / `[role=main]` / 内容容器，避开 `nav` / `header` / `footer` / `aside` / comment / related / sponsored 等模板区域，并建议保存 reader-like main content 与 schema 声明的 structured records。该字段仍是 directive-only，不自动修改 runtime，不复制 raw benchmark value、raw URL 或 raw text。
- `GeneratedScriptWorkflow.create_and_optionally_trial` 在 evaluate 之后自动调用 helper，把返回值写入 `result["evaluation_repair_feedback"]`；evaluate 没有 validation / benchmark / runtime failure evidence 或 schema 字段全通过时不输出该字段，避免把 accepted validation report 误当成 repair trigger。
- 新测试：`test_build_evaluation_repair_feedback_aggregates_failed_fields_without_raw_values`、`test_build_evaluation_repair_feedback_returns_none_when_no_validation_evidence`、`test_build_evaluation_repair_feedback_returns_none_when_schema_fields_pass`、`test_build_evaluation_repair_feedback_aggregates_runtime_failures_without_raw_values`、`test_build_evaluation_repair_feedback_aggregates_benchmark_quality_failures_without_raw_values`、`test_generated_workflow_attaches_evaluation_repair_feedback_when_validation_failures_present`。

### 12.13 第三轮已实现：workflow-level evaluation repair cycle（迭代 11）

把 12.11 / 12.12 的 evidence 和 provider 参数接成显式、成本有界的自动修复闭环：

- `GeneratedScriptWorkflow.create_and_optionally_trial(..., max_evaluation_repair_cycles=N)` 新增 workflow-level repair loop，`max_evaluation_repair_cycles` 默认 `0` 保持旧行为；`POST /api/generated-scripts` 会读取同名参数，要求非负整数并在 API 层限制 `<= 5`。
- 该循环只作用于 `use_generated_spec=True` 的 Generated Spec 路径。每轮 evaluate 后如果 `build_evaluation_repair_feedback()` 产生失败字段、失败 benchmark quality metric、失败 benchmark schema field 或 runtime failure feedback，workflow 会调用 `generate_spec(..., previous_evaluation_failures=[feedback])`，重新编译、注册、evaluate 修复后的脚本；legacy `generate()` path 不会进入该修复循环。
- 最终 API response 指向最后一次修复尝试，包含最终 `script_id`、`script_name`、`generation`、`evaluation`、`generated_spec` 和 `acceptance`；同时用 `evaluation_repair_attempts` / `evaluation_repair_cycles_used` 保留 compact attempt evidence。`generated_script_runs` 不新增表，仍只持久化最终尝试的 `generation_json`、`evaluation_json`、`script_id` 和 trial benchmark rows。
- feedback 仍只包含失败字段名、失败次数、失败 quality metric、`quality_repair_hints`、`failed_benchmark_schema_fields`、`benchmark_schema_repair_hints`、runtime failure profiles / repair hints、平均 fill rate 和 acceptance reason，不复制 raw URL、raw error text、raw field value、benchmark expected/actual 或完整 validation report；accepted 且 schema 字段全通过、没有失败 quality metric / benchmark schema field 且没有 runtime failure 的 validation report 不会触发 repair。
- 该功能不自动 promotion，不自动修改 route package，不绕过人工 review；benchmark scoring、`benchmark_dataset_id` 和 `benchmark_trial_urls` 会在每次 repaired evaluation 后重新应用。
- 新测试：`test_generated_workflow_retries_generated_spec_with_evaluation_repair_feedback`、`test_generated_workflow_retries_generated_spec_with_benchmark_schema_repair_feedback`、`test_generated_workflow_does_not_repair_generated_spec_when_schema_fields_pass`、`test_create_generated_script_passes_max_evaluation_repair_cycles`、`test_create_generated_script_rejects_non_integer_max_evaluation_repair_cycles`。

剩余 follow-up：

- helper 当前只覆盖 schema validation 失败；下一轮可扩展为同时聚合 capture 失败 / browser escalation hint / quality expectation failure，作为完整 evaluation feedback。

### 12.14 第三轮已实现：repair attempt summary 进入 run scorecard（迭代 12）

把 12.5 的 provider-level Generated Spec validation repair 和 12.13 的 workflow-level evaluation repair 接入长期可观测面：

- `GeneratedScriptWorkflow.create_and_optionally_trial()` 现在在写入 `generated_script_runs` 前生成 compact `generated_spec_repair_summary` 与 `evaluation_repair_summary`。前者只记录 `repair_attempt_count`、`repair_attempts_used` 和 status counts；后者只记录 evaluation repair attempt/cycle count 和最终 acceptance status counts。
- `serialize_generated_script_run_summary()` / `serialize_generated_script_run()` 会从 `generation_json.generated_spec_repair_summary` 与 `evaluation_json.evaluation_repair_summary` 派生 `repair_attempt_summary.profile=guardrails-instructor-inspired-generated-repair-attempt-summary-v1`，输出 `generation_repair_attempt_count`、`evaluation_repair_attempt_count`、`evaluation_repair_cycle_count`、`total_repair_attempt_count`、`repair_attempt_sources` 和 `repair_attempt_source_counts`。
- `repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1` 现在同时聚合 `validation_outcome_summary` 与 `repair_attempt_summary`，新增 `repair_attempted_run_count`、`generated_spec_repair_attempt_count`、`evaluation_repair_attempt_count`、`evaluation_repair_cycle_count`、`total_repair_attempt_count`、`repair_attempt_source_counts` 和 `repair_attempt_source_profiles`。
- 所有新增 summary / scorecard 都是 compact aggregation，只保留 counts/source breakdown；不会复制 provider validation `errors`、repair instructions、`previous_feedback`、raw URL、raw field value、raw prompt 或 raw completion。limitations 新增 `not_raw_repair_attempt_store`。
- 新测试：`test_generated_script_run_summary_includes_compact_repair_attempt_summary_without_raw_payloads`、`test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads`、`test_generated_workflow_forwards_max_repair_attempts_and_surfaces_repair_evidence`、`test_generated_workflow_retries_generated_spec_with_evaluation_repair_feedback`。

### 12.15 第三轮已实现：browser escalation summary 进入 run scorecard（迭代 13）

把 12.9 的即时 `browser_escalation_recommendation` 接入长期可观测面，让 reviewer 能直接看到最近 generated runs 中有多少需要考虑 selective render：

- `GeneratedScriptWorkflow.create_and_optionally_trial()` 现在会把 recommendation 压缩成 `browser_escalation_summary.profile=stagehand-browser-use-inspired-browser-escalation-summary-v1` 并写入最终 `evaluation_json`。summary 只保存 current/recommended runtime mode、trigger、reason count 和 reasons。
- `serialize_generated_script_run_summary()` / `serialize_generated_script_run()` 会从 `evaluation_json.browser_escalation_summary` 派生 run 列表/详情摘要，source 标为 `evaluation_json.browser_escalation_summary`，不复制 raw URL 或 raw validation payload。
- 新增 `GET /api/generated-scripts/browser-escalation-scorecard`。`browser_escalation_scorecard.profile=stagehand-browser-use-inspired-browser-escalation-profile-v1` 会聚合 `escalation_advisory_run_count`、`current_runtime_mode_counts`、`recommended_runtime_mode_counts`、`trigger_counts`、`reason_counts`、recommended runtime mode profiles 和 trigger profiles。
- 该路径仍是 advisory-only：limitations 包含 `compact_profile_only`、`recent_runs_only`、`advisory_only`、`not_automatic_trial_rerun`、`not_runtime_browser_capability_grant`、`not_raw_validation_store` 和 `raw_urls_not_returned`。它不自动发起 selective-render trial rerun，不授予 runtime browser capability，也不保存 raw validation store。
- 新测试：`test_generated_workflow_emits_browser_escalation_recommendation_when_requests_only_misses_schema_fields`、`test_generated_script_run_summary_includes_browser_escalation_summary_without_raw_payloads`、`test_browser_escalation_scorecard_aggregates_recent_advisories_without_raw_payloads`、`test_list_browser_escalation_scorecard_returns_recent_compact_profile`。

### 12.16 第三轮已实现：save-policy repair directives 进入 repair plan（迭代 14）

把 12.12 的 `save_policy_repair_directives` 从单次 workflow feedback 推进到长期 review / planning 面，避免 operator 只能看到失败 quality metric，而看不到应该修复保存策略还是字段抽取：

- `repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1` 现在会从 `validation_outcome_summary.failed_quality_metrics` 派生 compact `save_policy_repair_directive_count` 和 `save_policy_repair_directive_profiles`；`max_template_noise_ratio` 映射为 `reduce_template_noise`，`require_probably_readable` / `min_readability_score` / `expected_useful_text_digest` 映射为 `preserve_reader_main_content`。
- `generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1` 现在会输出 `batch_type=save_policy` 的 repair batches，并在排序上放在原始 quality metric 之后、schema field / repair target 之前；instruction kind 分别为 `tighten_save_policy_template_noise` 和 `improve_save_policy_content_selection`。
- 该聚合只消费 run summary 的 compact failed metric 列表，不读取 raw validation payload、raw URL、raw field value、raw benchmark expected/actual 或 previous feedback；它仍是 planning evidence，不自动 prompt retry、不自动改脚本、不自动晋升。
- 新测试：`test_generated_repair_plan_prioritizes_compact_reask_batches_without_raw_payloads`、`test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads`。

### 12.17 第三轮已实现：runtime failure 进入 generated repair plan（迭代 15）

继续闭合主线 3 的运行时反馈环：生成脚本 trial 失败不再只停留在 acceptance reason 或人工查看详情，而是进入 compact repair planning。

- `serialize_generated_script_run_summary()` / `serialize_generated_script_run()` 会从 `evaluation_json.trial_results` 中的 `success=false` 派生 `runtime_failure_summary.profile=generated-crawler-runtime-failure-summary-v1`，只保留 trial count、failed trial count 和低基数 error kind profiles；raw-like / URL-like / stack-like error kind 会归并为 `runtime_error`，raw URL、raw error text 不进入 summary。
- `generated_script_run_benchmarks.error_kind` 同样只保存归一化后的低基数 error kind，用于索引和聚合；完整 trial payload 仍保留在 `result_json`，避免把 error kind 列变成高基数字符串或 raw URL 载体。
- `repair_readiness_scorecard.profile=guardrails-instructor-inspired-generated-repair-readiness-profile-v1` 现在同时聚合 `runtime_failure_summary`，新增 `runtime_failure_count` 和 `runtime_failure_profiles`，runtime-only failed run 也会成为 `reask_candidate`。
- `generated_repair_plan.profile=guardrails-instructor-inspired-generated-repair-plan-v1` 现在会输出 `batch_type=runtime_failure`，排序在 save-policy 之后、schema field 之前；`TimeoutError` 映射为 `stabilize_runtime_timeout`，其他 error kind 映射为 `repair_runtime_execution`。
- limitations 从 `not_reask_runtime` 改为 `not_auto_runtime_repair_execution`：endpoint 已能规划 runtime failure repair batch，但仍不自动执行 runtime repair、不复制 raw URL / raw error、不自动晋升脚本。
- 新测试：`test_generated_repair_plan_batches_runtime_failures_without_raw_payloads`、`test_generated_repair_plan_normalizes_raw_like_runtime_error_kinds_without_raw_payloads`、`test_record_generated_script_run_normalizes_raw_like_benchmark_error_kind_column`。

### 12.18 第三轮已实现：ready-queue run-next 未知 result type 失败收敛（迭代 16）

继续硬化主线 2 的 worker/ready-queue 同步执行桥接，避免执行器 contract 漂移导致 URL claim 后卡死：

- `FrontierRunner.run_next_from_frontier_ready_queue()` 现在会在执行器返回后立即校验 result type；如果不是 `TrialBlockedResult`、`TrialCapturedResult` 或 `ScriptExecutionResult`，会抛出 `RuntimeError("ready queue run-next received an unsupported execution result type")` 并复用已有 exception 收敛路径。
- 收敛路径会把 lease / attempt 标为 `failed`，写入 `frontier_claim_update` 和 `frontier_result_commit` evidence，释放 host budget in-flight，把 frontier state 标为 retry，并把 ready queue row 改回 `retry`，避免 unknown result 让 hot row 长期停留在 `claimed`。
- 该路径仍是 at-least-once / synchronous bridge，不改变 exactly-once 边界；结果 commit ledger 继续提供 compact duplicate-risk evidence。
- 新测试：`test_run_next_from_frontier_ready_queue_requeues_unknown_execution_result`。

### 12.19 第三轮已实现：payload digest reference lookup limit hardening（迭代 17）

继续硬化主线 1 的 WARC revisit / payload dedupe primitive，避免底层 digest lookup 被未来调用方绕过上层 bounded profile 限制：

- `payload_digest_index_reference_matches()` 现在会拒绝 `limit < 1`、布尔 limit 和不可整数化 limit，错误为 `ValueError("limit must be >= 1")`。
- 同一 helper 会把 lookup 上限夹到 100，并要求 `content_length` 可整数化且非负，再执行 `digest_prefix + payload_digest + content_length + captured_at` 的 bounded scan；`capture_revisit_candidate_profile()` 仍继续对 operator profile 使用更小的 1..25 上限。
- 该改动不改变 payload 保存、不做 payload byte compare、不返回 raw URL / artifact path / payload bytes；只是让 content-addressed digest reference primitive 自身也具备 web-scale bounded scan 语义。
- 新测试：`test_payload_digest_index_reference_matches_rejects_unbounded_limit`、`test_payload_digest_index_reference_matches_rejects_negative_content_length`。

### 12.20 第三轮已实现：revisit candidate profile limit hardening（迭代 18）

继续把主线 1 的 WARC revisit 观察面收紧到可支撑 web-scale 的 bounded profile，而不是只依赖底层 lookup 防御：

- `capture_revisit_candidate_profile()` 现在会拒绝布尔、不可整数化或 `< 1` 的 `limit`，错误为 `ValueError("limit must be >= 1")`。
- 该 operator profile 仍把返回上限夹到 25；底层 `payload_digest_index_reference_matches()` 保持 100 上限，便于未来其他内部调用复用。
- 新测试：`test_capture_revisit_candidate_profile_rejects_boolean_limit`。

### 12.21 第三轮已实现：revisit candidate profile route limit exposure（迭代 19）

继续补齐主线 1 的 HTTP operator surface，让 route 层和 application 层的 bounded lookup 语义一致：

- `GET /api/captures/{capture_kind}/{capture_id}/revisit-candidate-profile?limit=5` 现在会把 `limit` query 参数显式传给 `capture_revisit_candidate_profile()`，默认值为 5。
- application 层抛出的 `ValueError("limit must be >= 1")` 会在 route 层映射为 HTTP 400，避免非法 query 参数表现为 500。
- 该改动不改变 payload 保存、不做 payload byte compare、不返回 raw URL / artifact path / payload bytes；只是让 WARC revisit candidate evidence 的 API 入口也保持 bounded scan 和明确错误边界。
- 新测试：`test_revisit_candidate_profile_route_forwards_limit`、`test_revisit_candidate_profile_route_returns_400_for_invalid_limit`。

### 12.22 第三轮已实现：frontier attempt error kind 低基数化（迭代 20）

继续把生成爬虫 runtime feedback 的低基数边界推进到搜索引擎式调度主线：`TrialExecutionError.error_kind` 可能来自外部 trial worker / generated crawler runtime，不能直接进入 `frontier_attempts`、decision audit 或长期 scorecard 聚合。

- `FrontierRunner._run_next_from_projection_fallback()` 在处理 `TrialExecutionError` 时会把 raw-like / URL-like / stack-like error kind 归并为 `runtime_error`，保留 `trial_execution_failed` reason。
- `frontier_attempts.error_kind`、attempt `result_json.error_kind` 和 `frontier_decision_audits.result_json.error_kind` 只传播短低基数错误类型，避免十亿级 URL / 千亿次 attempt 下把错误列变成 raw URL 或高基数字符串载体。
- 该变更不把 trial failure 计为 public URL/domain failure，仍保持 trial terminal outcome 不影响 host failure counter 的边界。
- 新测试：`test_run_next_trial_failure_normalizes_raw_like_error_kind_for_frontier_facts`。

### 12.23 第三轮已实现：ready-queue trial execution failure 语义对齐（迭代 21）

默认 `run_next()` 已 ready-queue-first，因此 generated crawler trial runtime failure 不能只在 projection fallback 中保持正确语义；ready-queue run-next 也必须把 `TrialExecutionError` 当作 trial terminal outcome，而不是正式网页抓取失败。

- `FrontierRunner.run_next_from_frontier_ready_queue()` 新增 `TrialExecutionError` 专用分支：返回 / attempt / lease / decision audit 的 status 为 `trial_failed`，`error_kind` 使用同一低基数归一化，reason 保持 `trial_execution_failed`。
- 该路径会释放 host in-flight，把 ready row 标为 blocked，写入 `row_key_json.run_next.status=trial_failed`，避免 hot row 立即重复 claim。
- 该路径不增加 `Url.consecutive_failures`、不覆盖 `Url.last_error_kind`、不增加 `ApexDomain.failure_count`，也不把 `TopicFrontierState` 标为 retry；trial worker / generated crawler runtime failure 不再污染 public crawl failure statistics。
- 新测试：`test_run_next_from_frontier_ready_queue_marks_trial_execution_error_without_public_failure`。

### 12.24 第三轮已实现：WARC export revisit reference 优先使用 digest index（迭代 22）

继续推进主线 1 的 Wayback-like payload dedupe：此前 operator `revisit-candidate-profile` 已优先读取 `capture_payload_digest_index`，但实际 `/export.warc` 的 revisit reference selection 仍会直接走 artifact 表扫描。这个不适合十亿 URL / 千亿 capture 下的导出路径。

- `_warc_revisit_reference_for_export()` 现在先用 `payload_digest_index_reference_matches()` 查找同 digest/length 且更早的 compact reference row；只有索引不可用、无命中或引用 capture/artifact 无法验证时才回退旧的 bounded artifact scan。
- 索引命中后仍会重新解析 reference capture 与 artifact，校验 artifact digest、content length、capture timestamp 和 target URI，再生成 `WARC-Type: revisit` / `WARC-Refers-To-*` headers；digest index 仍不是 payload byte compare、access-control decision 或 replay selection。
- 该改动把 operator evidence path 和实际 WARC revisit decision path 对齐，避免 profile 看起来可规模化而 export runtime 仍依赖 artifact scan。
- 新测试：`test_build_capture_warc_prefers_payload_digest_index_for_revisit_reference`。

### 12.25 第三轮已实现：content-addressed storage backend immutable write policy（迭代 23）

继续推进主线 1 的 content-addressed payload lifecycle hardening：artifact row 已按 digest/size 复用，但 backend 写入本身仍可能覆盖同 key object。对十亿级 URL / 千亿次 capture，content-addressed key 应该是 payload identity，不应被重复写覆盖。

- `LocalArtifactStorage.put_bytes()` 现在遇到已存在 key 时读取既有 bytes 并返回 `StoredArtifact` metadata，不再覆盖本地文件。
- `S3ArtifactStorage.put_bytes()` 现在使用 `IfNoneMatch="*"` 条件写；当 S3 返回 `PreconditionFailed` / `412` 时，视为同 content-addressed key 已由并发 writer 创建，返回 compact stored-artifact metadata。
- 该能力是 backend-level immutable write guard，补齐 DB row 复用之外的对象写入边界；它仍不是对象存储侧 Object Lock / retention policy、payload byte compare 或自动引用计数 GC。
- 新测试：`test_local_artifact_storage_treats_existing_content_addressed_key_as_immutable`、`test_s3_artifact_storage_uses_conditional_put_for_immutable_keys`、`test_s3_artifact_storage_reuses_existing_key_when_conditional_put_loses_race`。

### 12.26 第三轮已实现：evaluation repair 多轮累计反馈（迭代 24）

继续推进主线 3 的“运行中不断变准确”：workflow-level evaluation repair 已能把一次 compact failure feedback 回传给 `generate_spec`，但多轮 repair 时只传最近一次失败，可能导致模型修复新问题时遗忘早期失败字段或质量门禁。

- `GeneratedScriptWorkflow.create_and_optionally_trial()` 现在在 `max_evaluation_repair_cycles` 循环内维护累计 `evaluation_repair_feedback` 列表；每轮生成下一版 Generated Spec 时，`previous_evaluation_failures` 会包含此前所有 compact feedback。
- 该累计列表仍只包含 `build_evaluation_repair_feedback()` 产出的低噪声 evidence：失败字段/metric/error kind、计数、均值 fill rate 和 compact acceptance，不复制 raw URL、raw field value、raw error text、benchmark expected/actual 或 prompt/completion。
- 该改动让 Generated Spec repair loop 更像 Guardrails / Instructor 的多轮 re-ask history：下一轮不仅看最近症状，也能看到早期未解决或可能回归的失败信号；仍不自动晋升脚本或绕过人工 review。
- 新测试：`test_generated_workflow_passes_cumulative_evaluation_repair_feedback_across_cycles`。

### 12.27 第三轮已实现：frontier URL-seen filter key evidence（迭代 25）

继续推进主线 2 的十亿级 URL-seen dedupe 形状：此前已有 RedisBloom / RocksDB Bloom filter 的容量诊断和 bounded observation profile，但缺少单 URL 如何映射到 compact membership key 的可审计 evidence。

- 新增 `scheduler.url_identity.frontier_url_seen_filter_key()`：复用 `canonical_frontier_key()`，对 canonical key 取 SHA-256，输出 16 hex `canonical_hash_prefix`、`shard_id`、`filter_key=frontier-seen:shard=...:digest=...`、`membership_model=probabilistic_approximate_membership` 和 `raw_url_persisted=false`。
- 新增 `GET /api/frontier/seen-filter-key?url=...&shard_count=1024`，返回 `redisbloom-rocksdb-inspired-url-seen-filter-key-v1`；invalid `shard_count` 映射为 400。
- 该 endpoint 是 diagnostic key only：limitations 包含 `not_url_seen_store`、`not_runtime_membership_check`、`false_positive_possible` 和 `not_content_seen_fingerprint`，避免把 key evidence 伪装成已实现的 RedisBloom/RocksDB runtime membership store。
- 新测试：`test_frontier_url_seen_filter_key_compacts_canonical_url_without_raw_url`、`test_frontier_url_seen_filter_key_route_returns_compact_key_without_raw_url`。

### 12.28 第三轮已实现：generated near-duplicate storage-skip advisory（迭代 26）

继续推进主线 3 与主线 1 的交叉点：AI 生成站点爬虫已经能在 trial result 中产出 `near_duplicate_signature`，但此前只统计 fingerprint count，无法直接告诉 reviewer “这些结果可能是轻微改写正文，后续可以跳过重复保存”。

- `saved_information_summary` 现在会比较 trial results 中的 SimHash `near_duplicate_signature.fingerprint_hex`；当后一个 fingerprint 与前序 fingerprint 的 hamming distance 小于等于 8 时，附加 `near_duplicate_storage_skip_advisory.profile=simhash-inspired-generated-near-duplicate-storage-skip-advisory-v1`。
- advisory 只返回 `observed_fingerprint_count`、`unique_fingerprint_count`、完整 `near_duplicate_candidate_count`、`near_duplicate_cluster_count` 和 bounded `candidate_pairs`（trial index + hamming distance）；pair preview 用 `candidate_pair_limit`、`candidate_pair_count` 和 `candidate_pair_truncated` 说明是否还有未返回 pair，不复制 raw text、raw URL、field value 或 payload。
- limitations 包含 `compact_advisory_only`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_exact_content_hash`、`raw_text_not_returned` 和 `raw_urls_not_returned`；它是 future storage-skip / template-noise policy 的 review evidence，不会自动跳过 capture 保存、删除 payload 或替代 exact useful-text digest。
- 新测试：`test_serialize_generated_script_run_adds_near_duplicate_storage_skip_advisory`、`test_serialize_generated_script_run_counts_all_near_duplicate_candidates_when_pair_preview_truncates`。

### 12.29 第三轮已实现：saved-information scorecard 聚合 near-duplicate storage-skip pressure（迭代 27）

继续推进主线 3 的运行时学习面：单个 generated run 已经能暴露 near-duplicate storage-skip advisory，但 operator 需要在最近运行集合上看到这种重复保存压力，而不是逐个打开 run。

- `_saved_information_scorecard()` 现在只读取每个 run summary 中已经 compact 化的 `near_duplicate_storage_skip_advisory`，聚合 `near_duplicate_storage_skip_advisory_run_count`、`near_duplicate_storage_skip_candidate_count` 和 `near_duplicate_storage_skip_cluster_count`。
- 该 scorecard 不重新读取 trial raw payload、不复制 raw text/raw URL，也不把 advisory 变成自动 storage-skip executor；它只是把“生成爬虫可能重复保存轻微改写正文”的压力提升到 operator review 列表。
- 新测试：`test_saved_information_scorecard_aggregates_recent_run_saved_information_summaries` 覆盖 advisory 聚合字段。

### 12.30 第三轮已实现：promotion readiness 阻止 near-duplicate storage pressure 直接晋升（迭代 28）

继续推进主线 3 的“运行中不断变准确”：generated run 和 saved-information scorecard 已能看到 near-duplicate storage-skip pressure，但 promotion review 仍可能把 validation 全绿、accepted 的脚本直接列为 `review_candidate`。

- `_promotion_readiness_profile()` 现在从每个 run summary 的 `saved_information_summary.near_duplicate_storage_skip_advisory` 聚合 `near_duplicate_storage_skip_candidate_count` 和 `near_duplicate_storage_skip_cluster_count`。
- `thresholds` 新增 `max_near_duplicate_storage_skip_candidate_count=0`；其它 gate 已满足但 candidate count 大于 0 时，candidate profile 的 blockers 包含 `near_duplicate_storage_skip_pressure_present`，`promotion_status=needs_repair`。
- 该 gate 仍只影响人工 promotion review 排序，不自动改写脚本、不删除 payload、不执行 storage-skip，也不读取 raw trial text/URL。
- 测试：`test_promotion_readiness_profile_groups_recent_runs_without_raw_payloads` 覆盖 accepted + validation pass + near-duplicate pressure 被拦截。

### 12.31 第三轮已实现：repair plan 输出 near-duplicate storage-policy batch（迭代 29）

继续补齐主线 3 的闭环：promotion readiness 已能把 near-duplicate storage pressure 标为 `needs_repair`，但 repair plan 没有给出对应修复批次。

- `_generated_repair_plan()` 现在读取每个 run summary 中 compact 的 `saved_information_summary.near_duplicate_storage_skip_advisory`；candidate count 大于 0 的 run 会计入 reask candidate，并生成 `batch_type=storage_policy`、`name=near_duplicate_storage_skip_pressure`。
- 新 batch 的 `instruction_kind=tighten_near_duplicate_storage_skip_policy`，排序位于 save policy 之后、runtime failure 之前。
- 该 plan 仍不读取 raw URL/raw text/raw record，不执行 storage-skip、payload deletion、runtime repair 或自动晋升，只为后续 prompt / Generated Spec repair 提供 compact direction。
- 新测试：`test_generated_repair_plan_batches_near_duplicate_storage_pressure_without_raw_payloads`。

### 12.32 第三轮已实现：repair readiness 暴露 near-duplicate storage-policy pressure（迭代 30）

继续补齐主线 3 的 operator 观察面：repair plan 已能生成 storage-policy batch，但 readiness scorecard 还不能在 plan 前解释这种 batch 的来源。

- `_repair_readiness_scorecard()` 现在读取 run summary 中的 `saved_information_summary.near_duplicate_storage_skip_advisory`；candidate count 大于 0 的 run 会计入 `needs_repair_run_count` / `reask_candidate_count`。
- 新增 `storage_policy_repair_directive_count`、`storage_policy_repair_directive_profiles`、`near_duplicate_storage_skip_candidate_count` 和 `near_duplicate_storage_skip_cluster_count`，directive 名为 `near_duplicate_storage_skip_pressure`。
- 该 scorecard 仍只读取 compact advisory，不复制 raw URL、raw text 或 raw record value，也不执行 storage-skip / payload deletion。
- 测试：`test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads` 覆盖 storage-policy pressure 与 validation failure 混合聚合。

### 12.33 第三轮已实现：repair readiness / plan 明确 storage-policy 安全边界（迭代 31）

继续收紧主线 3 的运行时学习边界：readiness scorecard 和 repair plan 已能把 near-duplicate pressure 变成 storage-policy repair signal，但 API limitations 也必须明确它仍不是执行层。

- `_repair_readiness_scorecard()` 的 limitations 新增 `not_storage_skip_decision`、`not_payload_delete_decision` 和 `raw_text_not_returned`，说明它只聚合 compact advisory，不读取或返回正文，不做跳过保存或删除 payload 的决策。
- `_generated_repair_plan()` 的 limitations 同步新增 `not_storage_skip_decision`、`not_payload_delete_decision` 和 `raw_text_not_returned`；同时修正 repair-plan 的 `reask_candidate_count`，直接复用 scorecard 已经计入 storage pressure 的数量，避免 near-duplicate run 被重复计数。
- 文档同步更新 `docs/schema.md`、`docs/operator-quickstart.md` 和 `docs/architecture.md`，把该边界记录为 operator contract。
- 测试：`test_repair_readiness_scorecard_aggregates_recent_validation_failures_without_raw_payloads`、`test_generated_repair_plan_prioritizes_compact_reask_batches_without_raw_payloads` 和 `test_generated_repair_plan_batches_near_duplicate_storage_pressure_without_raw_payloads` 覆盖 limitations 与 reask 计数。

### 12.34 第三轮已实现：deletion approval gate 使用 latest decision（迭代 32）

继续硬化主线 1 的 content-addressed payload lifecycle：千亿级 capture 下对象删除必须支持撤销审批，不能因为旧 approved 记录仍在 ledger 中就继续放行。

- `cleanup_orphan_artifacts(..., required_approved_plan_id=...)` 现在查询同 plan id 的 latest decision；只有 latest decision 为 `approved` 时才继续重算当前 deletion plan id/digest。
- 如果同 plan 后续写入 `rejected`，旧 approved 不再放行删除，函数会在调用 storage backend delete 前抛出 `latest deletion plan decision is not approved`。
- digest match 仍保留：latest approved 的 `plan_digest` 必须与当前 storage/DB 状态重算出的 plan digest 一致，才会删除。
- 文档同步更新 `docs/schema.md`、`docs/operator-quickstart.md` 和 `docs/architecture.md`，把 deletion approval ledger 记录为 latest-decision gate，而不是 append-only approved existence check。
- 测试：`test_cleanup_orphan_artifacts_rejects_plan_when_latest_decision_is_rejected` 覆盖 approved 后 rejected 的撤销路径。

### 12.35 第三轮已实现：deletion approval latest-status 只读面（迭代 33）

继续硬化主线 1 的 operator lifecycle：删除执行前不仅要有门禁，还需要在 UI / 维护服务里看到当前 plan 是否仍处于 latest approved 状态。

- 新增 `artifact_storage_deletion_approval_status(db, plan_id=...)`，返回 `content-addressed-artifact-deletion-approval-status-v1`。
- status profile 暴露 `decision_count`、`latest_decision`、`latest_plan_digest`、`latest_approved_by`、`latest_decision_at`、candidate / blocked counts、`minimum_age_seconds` 和 `deletion_gate_open`。
- 新增 `GET /api/captures/artifact-storage-deletion-approval-status?plan_id=...`，复用同一 helper。该 route 只读 approval metadata，不保存完整 candidate key list、不读取 payload bytes、不执行删除。
- `deletion_gate_open=true` 只表示 latest decision 是 `approved`；真正删除仍必须在 `storage-audit --delete --require-approved-plan-id` 中重新计算当前 deletion plan id/digest。
- 测试：`test_artifact_storage_deletion_approval_status_reports_latest_decision_without_candidate_keys`、`test_artifact_storage_deletion_approval_status_reports_missing_plan_without_error` 和 `test_artifact_storage_deletion_approval_status_route_returns_latest_decision_profile`。

### 12.36 第三轮已实现：storage-audit CLI 暴露 approval-status（迭代 34）

继续把主线 1 的 deletion approval status 接到 operator 实际工作流：HTTP UI 能查 latest decision 后，命令行维护流程也需要同样的只读检查。

- `storage-audit --approval-status PLAN_ID` 会调用 `artifact_storage_deletion_approval_status()` 并输出 `content-addressed-artifact-deletion-approval-status-v1`。
- 该模式只读 approval metadata，不读取 payload bytes、不保存 candidate key list、不执行删除。
- `--approval-status` 不能与 `--delete`、`--deletion-plan`、`--reference-profile` 或 `--approve-plan` 混用；真正删除仍只能走显式 `--delete`，并可用 `--require-approved-plan-id` 重新计算 digest。
- 测试：`test_parser_includes_storage_approval_status_mode`、`test_main_storage_audit_approval_status_prints_latest_decision_and_closes_session` 和 `test_main_storage_audit_approval_status_rejects_delete_mode`。

### 12.37 第三轮已实现：approval-status 支持 current deletion plan digest precheck（迭代 35）

继续硬化主线 1 的删除前检查：operator 能看到 latest approved 还不够，还需要在执行删除前确认手头这份 deletion-plan JSON 是否仍与 latest decision 的 digest 一致。

- `artifact_storage_deletion_approval_status(..., current_plan=...)` 现在可读取当前 deletion plan JSON 中的 `plan_id` / `plan_digest`，输出 `current_plan_id`、`current_plan_digest`、`current_plan_id_matches_requested` 和 `current_plan_digest_matches_latest`。
- `storage-audit --approval-status PLAN_ID --approval-status-plan deletion-plan.json` 会把该 JSON 传给 status helper，用于 CLI 预检查。
- 该 precheck 不复制 `candidate_delete_keys`，不读取 payload bytes，也不执行删除；真正删除仍在 `storage-audit --delete --require-approved-plan-id` 中重新计算当前 storage/DB deletion plan id/digest。
- 测试：`test_artifact_storage_deletion_approval_status_compares_current_plan_digest_without_candidate_keys`、`test_parser_includes_storage_approval_status_current_plan_file`、`test_main_storage_audit_approval_status_reads_current_plan_file` 和 `test_main_storage_audit_approval_status_plan_requires_approval_status`。

### 12.38 第三轮已实现：approval-status 输出 current-plan ready gate（迭代 36）

继续收敛主线 1 的 operator 删除前检查：latest approval、plan id match 和 digest match 分散在多个字段里，容易让维护脚本误读。

- `artifact_storage_deletion_approval_status(..., current_plan=...)` 新增 `current_plan_ready_for_delete_gate`。
- 该字段只有在 `deletion_gate_open=true`、`current_plan_id_matches_requested=true` 且 `current_plan_digest_matches_latest=true` 时才为 true。
- 它只是预检查布尔值，不执行删除、不复制 candidate keys、不替代 `storage-audit --delete --require-approved-plan-id` 的当前 storage/DB digest 重算。
- 测试：`test_artifact_storage_deletion_approval_status_compares_current_plan_digest_without_candidate_keys` 覆盖 ready=true，`test_artifact_storage_deletion_approval_status_marks_current_plan_not_ready_when_digest_differs` 覆盖 latest approved 但 current digest mismatch 时 ready=false。

### 12.39 第三轮已实现：HTTP approval-status 支持 compact current-plan precheck（迭代 37）

继续把主线 1 的删除前检查从 CLI 对齐到维护 UI / 后台服务：前端或维护服务通常已经拿到 deletion-plan JSON，但 status API 不应接收完整 `candidate_delete_keys`。

- `GET /api/captures/artifact-storage-deletion-approval-status` 新增可选 query 参数 `current_plan_id` 和 `current_plan_digest`。
- 两个参数必须成对提供；只传其中一个会返回 400：`current_plan_id and current_plan_digest must be provided together`。
- 成对提供时 route 只构造 `{plan_id, plan_digest}` 形式的 compact `current_plan` 并调用 `artifact_storage_deletion_approval_status()`，输出 `current_plan_id_matches_requested`、`current_plan_digest_matches_latest` 和 `current_plan_ready_for_delete_gate`。
- 该 HTTP precheck 不接收、不保存、不返回 `candidate_delete_keys`，不读取 payload bytes，也不执行删除；真正删除仍由 `storage-audit --delete --require-approved-plan-id` 在执行时重算当前 storage/DB deletion plan digest。
- 测试：`test_artifact_storage_deletion_approval_status_route_forwards_current_plan_digest_precheck` 和 `test_artifact_storage_deletion_approval_status_route_rejects_partial_current_plan_precheck`。

### 12.40 第三轮已实现：PSL apex backfill migration（迭代 38）

继续推进主线 2 的十亿级 frontier 域名归属正确性：运行时代码已使用 PSL-aware apex extraction，但历史 `apex_domains` / `full_domains` 仍可能保留旧的 last-two-label split，例如把 `forum.example.co.uk` 折叠到 `co.uk`。

- 新增 Alembic 迁移 `0039_backfill_psl_apex_domains`，down revision 为 `0038_add_artifact_storage_deletion_approvals`。
- 迁移按现有 `full_domains` 的旧 `(subdomain, apex_hostname)` 还原 FQDN，用 `tldextract.TLDExtract(include_psl_private_domains=True, suffix_list_urls=())` 离线重算规范 apex/subdomain。
- 如果目标 full-domain row 已存在，迁移会把 `urls.full_domain_id` 和 `frontier_ready_queue.full_domain_id` / `apex_domain_id` 从旧 row 指向目标 row，并 soft-delete 旧 full-domain row；如果目标不存在，则原地更新该 full-domain row 到新 apex/subdomain。
- 对只含 `apex_domain_id` 的聚合引用，迁移只在旧 apex 明确映射到单一新 apex 时迁移 `host_budget_states` 和 `domain_route_packages`；如果一个旧 apex 会拆成多个新 apex，则保守跳过，避免错误拆分历史预算或 route package。
- 该迁移 one-way，不读取 payload bytes、不创建新 runtime queue、不执行抓取，也不能无损拆分已经混合多个新 apex 的历史聚合统计。
- 测试：`test_psl_apex_backfill_migration_metadata_and_mapping`、`test_psl_apex_backfill_migration_merges_full_domain_references` 和 `test_alembic_revision_graph_loads_psl_apex_backfill_head`。

### 12.41 第三轮已实现：pending response body compressed storage plan + inline envelope（迭代 39）

继续推进主线 1 的存储/WAL 压力收敛：`PendingNetworkResponse.body_bytes` 仍在 Postgres `LargeBinary`，browser pending resource 多时会放大数据库与 WAL；在完整迁出对象存储前，先落一个兼容 inline compression envelope。

- 新增 `capture_pending_response_body_storage_plan()`，返回 `pending-network-response-compressed-body-storage-plan-v1`。
- 新增 `GET /api/captures/pending-response-body-storage-plan`，参数包括 `expected_pending_response_count`、`average_body_bytes`、`text_body_rate`、`text_compression_ratio`、`binary_compression_ratio` 和 `shard_count`。
- profile 用 `storage_model=metadata_row_plus_compressed_external_body_object` 估算 raw body bytes、zstd / brotli 候选压缩后的 body bytes、body storage bytes saved、Postgres WAL bytes avoided、metadata row shape 和对象 key shape `pending-network-responses/{shard_id}/{sha256_prefix}/{sha256}.{codec}`。
- 新增 `encode_pending_response_body()` / `decode_pending_response_body()` / `pending_network_response_body()`，大且压缩收益为正的 body 会写成 `pending-network-response-compressed-body-envelope-v1` inline gzip envelope，小 body 或压缩不划算的 body 保持 raw。
- `store_pending_network_response()` 写入时会使用该 envelope；`consume_pending_network_response()` 返回 decoded view，不改写原始压缩 row；replay pending fallback 读取时通过同一 helper 自动解包，旧 raw row 保持兼容。
- 该 profile 仍是外置对象存储容量与迁移边界诊断：limitations 包含 `capacity_plan_only`、`external_brotli_zstd_gzip_body_object_runtime`、`gzip_fallback_when_optional_codecs_unavailable`、`inline_gzip_envelope_backward_compatible`、`external_body_metadata_columns_prepared` 和 `not_payload_integrity_verification`。当前已有 brotli/zstd/gzip codec runtime；可选 codec 缺失或收益不足时会 fallback 到 gzip，但还不是完整 payload integrity verification。
- 测试：`test_pending_response_body_storage_plan_estimates_wal_savings_for_compressed_external_body_store`、`test_pending_response_body_storage_plan_rejects_invalid_inputs`、`test_pending_response_body_storage_plan_route_returns_capacity_descriptor`、`test_pending_network_response_body_envelope_round_trips_large_compressible_payload`、`test_store_pending_network_response_compresses_body_at_rest`、`test_consume_pending_network_response_returns_decoded_body_without_rewriting_stored_payload` 和 `test_replay_resource_decodes_compressed_parent_scoped_pending_network_response`。

### 12.42 第三轮已实现：pending response external body metadata schema（迭代 40）

承接上一轮 inline gzip envelope，先补齐从 Postgres `body_bytes` 迁出到外置 body object store 所需的 nullable metadata schema，避免后续运行时写对象时再阻塞于表结构。

- 新增 Alembic 迁移 `0040_add_pending_response_external_body_metadata`，down revision 为 `0039_backfill_psl_apex_domains`。
- `PendingNetworkResponse` 新增 nullable columns：`body_storage_backend`、`body_storage_path`、`body_digest`、`body_compression_codec`、`body_uncompressed_size`、`body_compressed_size` 和 `body_storage_json`。
- 新增索引 `ix_pending_network_responses_body_digest` 与 `ix_pending_network_responses_body_storage_path`，分别服务 digest 去重/校验 lookup 和 backend+path 定位。
- 保持 `body_bytes` 非空，当时运行时仍写 inline gzip envelope 或 raw body；新增 metadata columns 只是 schema 准备，不改变 replay pending fallback 行为，也不实现外置对象写入/read fallback。
- `capture_pending_response_body_storage_plan()` 当时只把 runtime 状态标为 inline gzip envelope、尚无 external body object store、尚无 zstd/brotli runtime codec，并继续保留 `not_payload_integrity_verification`。这些历史限制在后续迭代 41/43 已分别被 external body object runtime 和 brotli/zstd/gzip codec policy 替换，避免把旧 limitation 名称继续误读为当前能力。
- 测试：`test_pending_network_response_external_body_metadata_columns_and_indexes`、`test_pending_network_response_external_body_metadata_migration_metadata` 和 `test_alembic_revision_graph_loads_pending_response_external_body_metadata_head`。

### 12.43 第三轮已实现：pending response external gzip body object runtime（迭代 41）

承接 `0040` metadata schema，本轮把大且可压缩的 browser pending resource body 真正移出 Postgres row，降低 pending resource 多时的 row / WAL 压力，同时保持旧 inline envelope 与 raw row 可读。

- 新增 `compress_pending_response_body_for_external_object()` 和 `pending_response_external_body_storage()`。当 body 大于阈值且 gzip 后有明显收益时，运行时写入 `pending-network-response-external-body-object-v1` object，key 形状为 `pending-network-responses/{shard_id}/{sha256_prefix}/{sha256}.gzip`。
- `store_pending_network_response()` 对外置 body row 写入 `body_storage_backend=artifact-storage`、`body_storage_path`、`body_digest=sha256:<hex>`、`body_compression_codec=gzip`、`body_uncompressed_size`、`body_compressed_size` 和 `body_storage_json`，并把 `body_bytes` 置为空 bytes 以保持非空 schema 兼容。
- `pending_network_response_body()` 会优先读取 `body_storage_path` 指向的 object，按 `body_compression_codec` 解压，并校验 `body_uncompressed_size` 与 `body_digest`；没有外置 metadata 时继续走旧 `decode_pending_response_body()`，因此 raw row 和 `pending-network-response-compressed-body-envelope-v1` 旧 row 均保持兼容。
- `consume_pending_network_response()` 和 replay pending fallback 复用同一 decoded helper，因此外置 object、旧 inline envelope 和 raw bytes 都能返回解码后的 response body，且 consume view 不会把原 row 改写回 body bytes。
- `capture_pending_response_body_storage_plan()` 的 limitations 改为 `external_brotli_zstd_gzip_body_object_runtime`、`gzip_fallback_when_optional_codecs_unavailable`、`inline_gzip_envelope_backward_compatible`、`external_body_metadata_columns_prepared` 和 `not_payload_integrity_verification`。
- 测试：`test_store_pending_network_response_moves_large_body_out_of_row`、`test_store_pending_network_response_writes_large_body_to_external_object`、`test_pending_network_response_body_reads_external_object_and_verifies_digest`、`test_pending_network_response_body_decodes_without_mutating_row` 和 `test_consume_pending_network_response_returns_decoded_body_without_rewriting_stored_payload`。

### 12.44 第三轮已实现：pending response body object lifecycle reference safety（迭代 42）

承接外置 pending body object runtime，本轮补齐删除安全边界：对象生命周期审计不能只看 `get_artifacts` / `post_artifacts`，否则 `pending-network-responses/...gzip` 会被误判成 orphan。

- `application/storage_lifecycle.py` 的 active reference 集合现在包含 `PendingNetworkResponse.body_storage_path`，与未删除 GET/POST artifact row 一起参与 audit、deletion plan 和 cleanup。
- `artifact_storage_deletion_plan()` 遇到仍被 pending response row 引用的 pending body object 时，会把 key 放入 `blocked_referenced_keys`，不会放入 `candidate_delete_keys`。
- `cleanup_orphan_artifacts()` 复用同一 reference 集合，因此显式删除也不会删除仍被 pending response body metadata 引用的 object。
- `artifact_storage_reference_profile()` 现在输出顶层 `pending_response_reference_count`，并在每个 `top_referenced_keys` item 中输出 `pending_response_reference_count`，便于 operator 区分 GET/POST artifact 引用和 pending response body object 引用。
- 该改动仍是 metadata-only lifecycle safety，不读取 payload bytes、不做自动引用计数 GC，也不替代对象存储侧 lifecycle / object lock policy。
- 测试：`test_artifact_storage_deletion_plan_blocks_pending_response_body_objects`、`test_cleanup_orphan_artifacts_does_not_delete_pending_response_body_objects`、`test_artifact_storage_reference_profile_counts_pending_response_body_references` 和既有 reference profile 回归。

### 12.45 第三轮已实现：pending response brotli/zstd/gzip codec policy（迭代 43）

继续收敛主线 1 的 pending body 存储成本：外置 object runtime 不再只写 gzip，而是按 content type 选择更合适的压缩 codec，并保留 gzip 作为可用性 fallback。

- `pyproject.toml` 新增运行时依赖 `brotli` 与 `zstandard`。
- `pending_response_external_body_storage()` 现在按 codec 候选顺序尝试压缩：文本类 content type（`text/*`、HTML、JSON、JavaScript、XML、CSS、SVG）优先 brotli，再 zstd，再 gzip；二进制优先 zstd，再 gzip。只有压缩收益超过阈值才写外置 object。
- object key suffix 按 codec 区分：gzip -> `.gzip`，brotli -> `.br`，zstd -> `.zst`；`body_compression_codec` 保存实际 codec，`body_storage_json.codec_source` 记录 codec source。
- `pending_network_response_body()` 的外置 object read path 支持 `gzip`、`brotli` 和 `zstd` 解码，并继续校验 `body_uncompressed_size` 与 `body_digest`。
- 如果 brotli/zstd 依赖在运行环境不可用，压缩选择会跳过不可用 codec 并 fallback 到 gzip；旧 raw row 与 `pending-network-response-compressed-body-envelope-v1` inline gzip envelope 仍保持兼容。
- `capture_pending_response_body_storage_plan()` 的 `compression_policy` 现在声明 `text_algorithm_candidates=["brotli","zstd","gzip"]`、`binary_algorithm_candidates=["zstd","gzip"]`，limitations 使用 `external_brotli_zstd_gzip_body_object_runtime` 和 `gzip_fallback_when_optional_codecs_unavailable`。
- 测试：`test_store_pending_network_response_prefers_brotli_for_text_body_when_available`、`test_store_pending_network_response_prefers_zstd_for_binary_body_when_available` 和 `test_pending_network_response_body_decodes_brotli_and_zstd_external_objects`。

### 12.45z 第三轮补强：zstd dictionary training capacity plan（迭代 82z）

承接 pending response brotli/zstd/gzip codec runtime，本轮没有再次改 compressor，而是对照 Zstandard dictionary builder 的 sample training / dictionary artifact 机制，把 dictionary training、selection registry 和 mapping index 先落成只读容量计划。关键边界是：当前不训练 dictionary、不接入 runtime compressor、不重压缩既有 payload、不改变 WARC/WACZ writer。

- 更新 `docs/external-project-research/zstandard-dictionary/README.md`，记录官方 dictionary builder 对样本数量、训练集大小和 data-type-specific dictionary 的约束，并把该研究归到主线 1。
- 新增 `capture_zstd_dictionary_training_plan()` 和 HTTP `GET /api/captures/zstd-dictionary-training-plan?expected_compressed_object_count=10000000000&average_compressed_body_bytes=32768&dictionary_segment_count=4096&samples_per_dictionary=10000&average_sample_bytes=8192&target_dictionary_bytes=131072&dictionary_rotation_days=30&mapping_row_bytes=96&expected_dictionary_compression_savings_rate=0.12&shard_count=1024`。
- profile 为 `zstd-dictionary-training-capacity-plan-v1`，`compression_model=zstd_external_body_object_plus_segment_dictionary_registry`。
- plan 估算 baseline compressed body bytes、dictionary-compressed body bytes、incremental saved bytes、dictionary artifact bytes、mapping index bytes、net storage saved bytes、objects per dictionary、dictionary artifact count 和 per-shard mapping pressure。
- `dictionary_training.segment_key_fields` 使用 content-type bucket、site/host hash prefix、topic/crawl profile 和 capture month；`dictionary_artifacts.artifact_key_shape=zstd-dictionaries/{segment_id}/{rotation_epoch}/{dictionary_digest}.dict`；`dictionary_mapping_index.row_shape` 只保存 body digest prefix、content type bucket、segment id、dictionary digest/version、rotation epoch 和 codec level。
- `rotation_policy.activation_gate=operator_reviewed_benchmark_before_runtime_use`，reader 侧要求 `dictionary_digest_must_match_body_metadata_before_decompression`，避免 dictionary 版本和 compressed object metadata 脱节。
- limitations 明确 `capacity_plan_only`、`not_dictionary_trainer`、`not_runtime_compressor`、`not_warc_writer`、`not_wacz_builder`、`not_payload_recompression_job`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 zstandard-dictionary research note。
- 测试：`test_capture_zstd_dictionary_training_plan_sizes_dictionary_registry_and_mapping_index`、`test_capture_zstd_dictionary_training_plan_rejects_invalid_inputs`、`test_zstd_dictionary_training_plan_route_returns_capacity_descriptor`、`test_zstd_dictionary_training_plan_route_rejects_invalid_inputs`、route mount 和 documentation baseline 覆盖。

### 12.46 第三轮已实现：artifact reference profile byte evidence（迭代 44）

承接 pending body object lifecycle safety，本轮把 reference profile 从“只看引用次数”推进到“能按 metadata 判断成本热点”。在十亿 URL / 千亿抓取规模下，operator 需要知道哪些 storage key 被多次引用，也需要知道这些引用背后的逻辑字节与去重对象字节，否则删除审批和 lifecycle 调优只能看 key 数。

- `artifact_storage_reference_profile()` 顶层新增 `active_reference_bytes`、`distinct_referenced_storage_bytes` 和 `unknown_size_reference_count`。
- 每个 `top_referenced_keys` item 新增 `active_reference_bytes`、`referenced_storage_bytes`、`get_reference_bytes`、`post_reference_bytes`、`pending_response_reference_bytes` 和 `unknown_size_reference_count`。
- GET/POST artifact 使用 `size_bytes`，pending response body object 使用 `body_compressed_size`；缺失或非法 size 不猜测，计入 unknown size reference。
- `active_reference_bytes` 表示按引用累计的逻辑字节，`distinct_referenced_storage_bytes` / per-key `referenced_storage_bytes` 表示同一 storage key 去重后的对象字节，帮助 operator 区分“复用率高”和“真实存储占用大”。
- 该 profile 仍是 metadata-only，不读 payload bytes，不做自动 GC，也不替代对象存储侧 lifecycle policy。
- 测试：`test_artifact_storage_reference_profile_counts_active_references_by_key_and_kind`、`test_artifact_storage_reference_profile_excludes_soft_deleted_rows_from_active_references` 和 `test_artifact_storage_reference_profile_counts_pending_response_body_references`。

### 12.47 第三轮已实现：AI provider call usage evidence（迭代 45）

对照 AI 生成爬虫主线，当前 Generated Spec repair / benchmark / scorecard 已经能形成“生成 -> trial -> compact feedback -> repair”的闭环，但缺少每次 provider 调用的 token usage 与 attempt evidence。本轮先补最小成本观测基础，不引入价格表、不做预算拦截，也不做 LLM cache。

- `ClaudeProvider._call_json_response()` 成功返回时会为本次 Responses API 调用生成 `ai_call.profile=openai-responses-ai-call-usage-v1`。
- `ai_call` 记录 `model`、`prompt_key`、`prompt_version`、`prompt_schema_name`、`attempt_count`、`duration_ms` 和 provider response `usage` 中的 `input_tokens` / `output_tokens` / `total_tokens` 等非负整数 token counters。
- `profile()`、`generate()`、`generate_spec()` 和 `summarize_page()` 会把 `ai_call` 放入外层 provider payload；Generated Spec 的 Pydantic schema validation 前会先移除内部 metadata，避免污染模型输出契约。
- `ai_call` 不复制 raw prompt、raw completion、sample URL、HTML 或 API key；它会随现有 `profile_json`、`generation_json` 或 sample summary JSON 持久化，成为后续 token 成本汇总、预算 gate、prompt cache hit-rate 统计的基础。
- 当前仍不是价格估算、预算执行、LLM response cache 或长期学习记忆。
- 测试：`test_claude_provider_profile_records_ai_call_usage_without_raw_payloads` 和既有 `test_claude_provider.py` 全文件回归。

### 12.48 第三轮已实现：paged artifact deletion plan（迭代 46）

承接 storage lifecycle hardening，当前全量 `artifact_storage_deletion_plan()` 仍需要一次性列出 storage backend 的全部 key，并全量加载 DB active references；这在十亿级 URL / 千亿抓取产生的对象桶上不可持续。本轮先补一个兼容的 page-scope primitive，不破坏旧接口。

- storage backend 新增 `list_keys_page(prefix, limit, cursor)`：local backend 使用稳定排序和 offset cursor，S3 backend 使用 `list_objects_v2(MaxKeys, ContinuationToken)`。
- 新增 `artifact_storage_deletion_plan_page()`，返回 `content-addressed-artifact-deletion-plan-page-v1`、`next_cursor` 和 `has_more`。
- paged plan 只扫描当前 page 的 storage keys，并通过 `storage_path IN (...)` / `body_storage_path IN (...)` 对这一页 key 做 DB reference lookup，不构造全量 referenced set。
- page cursor、next cursor 和 page limit 会进入 `plan_fingerprint`，让单页候选集合可被审批/审计引用；该 plan 是 page-scope，不承诺跨页一致快照。
- CLI 新增 `storage-audit --deletion-plan --page --cursor ...`；HTTP `GET /api/captures/artifact-storage-deletion-plan` 可用 `paged=true` 或 `cursor=...` 返回 page profile。
- 当前只新增 paged dry-run plan；真正 `--delete` 仍沿用旧全量路径，后续可再把 deletion execution 也切到 approved page plan。
- 测试：`test_local_artifact_storage_lists_key_pages_with_cursor`、`test_s3_artifact_storage_lists_key_page_with_continuation_token`、`test_artifact_storage_deletion_plan_page_uses_paged_storage_and_candidate_reference_lookup`、`test_artifact_storage_deletion_plan_route_forwards_page_cursor`、`test_parser_includes_storage_deletion_plan_page_cursor` 和 `test_main_storage_audit_deletion_plan_page_prints_report_and_closes_session`。

### 12.49 第三轮已实现：approved paged artifact deletion execution（迭代 47）

承接迭代 46，paged deletion plan 已能避免全量 list 生成审批材料，但真正 `storage-audit --delete` 仍会回到旧全量扫描路径。本轮补齐 page-scoped deletion execution，让超大对象桶可以按已批准的单页 plan 删除。

- 新增 `cleanup_orphan_artifacts_for_deletion_plan_page()`，输入 `content-addressed-artifact-deletion-plan-page-v1` plan JSON。
- 执行前查询 `artifact_storage_deletion_approvals` latest decision，要求同 plan id 的 latest decision 为 `approved`，且 approved ledger 中的 `plan_digest` 与输入 plan digest 一致。
- 执行前重新计算同一页 plan：复用 plan 的 `prefix`、`page_limit`、`page_cursor` 和 `minimum_age_seconds`，再次调用 `artifact_storage_deletion_plan_page()`；只有当前 plan id/digest 与已批准 plan 完全一致时才删除。
- 删除只作用于当前页的 `candidate_delete_keys`，返回 `content-addressed-artifact-deletion-plan-page-delete-v1`、`deleted_keys`、`approval_gate` 和 `current_deletion_plan_digest`。
- CLI 新增 `storage-audit --delete --approved-plan-page page-deletion-plan.json`。该模式不能与 `--require-approved-plan-id` 混用，避免把 page-scoped approval gate 和旧全量 approval gate 混在一起。
- 当前没有新增 HTTP 删除 endpoint；对象删除仍只通过显式 CLI 执行。
- 测试：`test_cleanup_orphan_artifacts_for_deletion_plan_page_recomputes_page_and_deletes_only_matching_candidates`、`test_cleanup_orphan_artifacts_for_deletion_plan_page_rejects_digest_mismatch_without_deleting`、`test_parser_includes_storage_approved_plan_page_delete`、`test_main_storage_audit_delete_approved_plan_page_reads_plan_and_uses_page_delete`、`test_main_storage_audit_approved_plan_page_requires_delete` 和 `test_main_storage_audit_approved_plan_page_rejects_full_scan_approval_gate`。

### 12.50 第三轮已实现：AI call usage scorecard（迭代 48）

承接迭代 45 的 provider-level `ai_call` evidence，本轮把 token / attempt / duration usage 纳入 generated run 聚合面，让主线 3 的生成、修复和 trial feedback 能先具备成本观测基础，再考虑预算 gate 或 cache policy。

- 新增 `GET /api/generated-scripts/ai-call-usage-scorecard`，返回 `ai_call_usage_scorecard.profile=openai-responses-generated-ai-call-usage-scorecard-v1`。
- scorecard 从最近 generated runs 的 `profile_json`、`generation_json` 和 `sample_summaries_json` 中读取 `ai_call.profile=openai-responses-ai-call-usage-v1`，聚合 input/profiled/unprofiled run counts、`ai_call_count`、input/output/total token totals、attempt/duration totals、`average_total_tokens_per_profiled_run`、prompt key profiles、stage profiles、model profiles 和 bounded `top_token_call_profiles`。`prompt_key_profiles` 现在是 bounded prompt 热点 preview，并输出 `prompt_key_profile_limit`、`prompt_key_profile_count`、`prompt_key_profile_total_count` 和 `prompt_key_profile_truncated`；`stage_profiles` 现在也是 bounded stage 热点 preview，并输出 `stage_profile_limit`、`stage_profile_count`、`stage_profile_total_count` 和 `stage_profile_truncated`；`model_profiles` 现在是 bounded model 热点 preview，并输出 `model_profile_limit`、`model_profile_count`、`model_profile_total_count` 和 `model_profile_truncated`，避免 prompt/stage/model 实验或 repair loop 产生的高基数 prompt key / stage / model name 把 scorecard 响应膨胀成隐式 prompt/stage/model catalog。测试：`test_ai_call_usage_scorecard_bounds_stage_profiles`。
- `top_token_call_profiles` 只输出 run id、stage、prompt key、model、input/output/total tokens、attempt count 和 duration ms，用于先定位高 token prompt/stage 热点；`top_token_call_limit`、`top_token_call_count` 和 `top_token_call_truncated` 会说明热点列表的 bounded 返回边界，避免 operator 把截断列表误读为完整调用集合。
- limitations 包含 `compact_profile_only`、`recent_runs_only`、`token_usage_only`、`top_token_calls_bounded`、`not_price_estimate`、`not_budget_enforcement`、`not_prompt_cache`、`raw_prompts_not_returned`、`raw_completions_not_returned` 和 `raw_urls_not_returned`。
- 该 endpoint 不新增 usage 表，不返回 raw prompt、raw completion、raw URL、HTML 或 API key，也不做价格估算、预算执行或 prompt cache 命中统计。
- 测试：`test_ai_call_usage_scorecard_aggregates_provider_usage_without_raw_payloads` 和 `test_ai_call_usage_scorecard_route_uses_bounded_limit`。

### 12.51 第三轮已实现：artifact reference profile bounded hotspot metadata（迭代 49）

承接 storage lifecycle reference profile 的成本证据，本轮把 top referenced key list 的返回边界显式化。这个 profile 面向删除前审计和 operator UI；十亿级 URL / 千亿次抓取下，任何 top list 都必须带上 limit/count/truncated，避免被误读为完整全集。

- `artifact_storage_reference_profile()` 顶层新增 `top_referenced_key_limit`、`top_referenced_key_count` 和 `top_referenced_key_truncated`。
- `top_referenced_keys` 仍按 active reference count 降序、storage key 升序排序，并只返回 bounded list；limit 为 0 时可返回空 list，同时通过 truncated 标出仍有未返回热点。
- limitations 新增 `top_referenced_keys_bounded`，明确该列表只是热点视图，不是完整 reference index。
- 该 profile 仍只读 metadata，不读取 payload bytes，不返回 raw URL，也不做自动引用计数 GC。
- 测试：`test_artifact_storage_reference_profile_counts_active_references_by_key_and_kind` 和 `test_artifact_storage_reference_profile_marks_top_referenced_keys_truncated`。

### 12.52 第三轮已实现：frontier observation exact-limit truncation probe（迭代 50）

承接 URL-seen / cardinality observation profiles，本轮修正 bounded runtime projection 的截断语义。此前 `sample_coverage.truncated` 使用 `len(projected) >= limit`，当样本刚好等于 limit 时会误报“还有后续”，这会让 operator 在十亿级 frontier 观察面上误判样本覆盖缺口。

- `frontier_cardinality_observation_profile()` 现在内部请求 `limit + 1` 个 projection item，只对前 `limit` 条做 projected URL count、domain/host queue count、status bucket 和 topic score bucket 聚合。
- `frontier_url_seen_observation_profile()` 同样使用 `limit + 1` projection probe，只对前 `limit` 条做 canonical key / duplicate cluster / false-positive budget 聚合。
- 两个 profile 的 `sample_coverage.truncated` 现在只有在实际存在第 `limit + 1` 条时才为 true；样本数量刚好等于 limit 时保持 false。
- 文档明确这仍是 bounded runtime projection observation，不返回 raw URL，不创建 runtime URL-seen filter 或 HLL counter。
- 测试：`test_frontier_cardinality_observation_profile_does_not_mark_exact_limit_truncated` 和 `test_frontier_url_seen_observation_profile_does_not_mark_exact_limit_truncated`。

### 12.53 第三轮已实现：worker rebalance exact-limit truncation probe（迭代 51）

承接迭代 50，本轮把同一 exact-limit 截断语义应用到 worker membership churn diagnostic。`frontier_worker_rebalance_plan()` 面向 UbiCrawler / Rendezvous hashing 启发的 worker ownership 观察面；如果刚好采到 `limit` 条 projection 就标记 truncated，会让 operator 误以为 worker set churn estimate 缺失后续样本。

- `frontier_worker_rebalance_plan()` 现在内部请求 `limit + 1` 个 projection item，只把前 `limit` 条 URL 传给 `scheduler.url_identity.frontier_worker_rebalance_plan()`。
- `sample_coverage.truncated` 只有在实际存在第 `limit + 1` 条 projection item 时才为 true；样本数量刚好等于 limit 时保持 false。
- 返回 profile、worker set hash、moved host / URL count、movement rate、per-worker delta 和 bounded moved-host hash samples 不变，仍不返回 raw URL / raw host。
- 文档明确该 endpoint 仍只是 rebalance diagnostic，不是 live worker claim、worker lease、failure detector 或 consistent hash ownership runtime。
- 测试：`test_frontier_worker_rebalance_plan_does_not_mark_exact_limit_truncated` 和既有 `test_frontier_worker_rebalance_plan_uses_bounded_projection_without_raw_urls`。

### 12.54 第三轮已实现：frontier queue summary bounded metadata（迭代 52）

承接 Heritrix-inspired host queue observation，本轮把 `frontier_queue_summary` 的 bounded list 边界显式化。该 summary 会进入 `GET /api/frontier/next-decision` 和 `frontier_decision_audits.decision_json.frontier_queue_summary`，如果只有 `queues` 列表而没有返回数量/截断语义，operator UI 容易把有限 host queue 样本误读为完整 frontier。

- `_frontier_queue_summary()` 保留旧字段 `queue_count`、`limit` 和 `truncated`，同时新增 `queue_limit`、`returned_queue_count` 和 `queue_truncated`。
- `queues` 仍按 total 降序、queue key 升序返回前 `queue_limit` 个 host queue，每个 queue item 继续包含 total / eligible / blocked / suppressed / terminal / unknown、`next_eligible_at` 和 `max_priority`。
- `queue_count` 表示本次 bounded runtime projection 中观察到的 host queue 总数；`returned_queue_count` 表示实际返回的 host queue 条数；`queue_truncated=true` 表示还有未返回 host queue。
- 该 summary 仍是 bounded runtime projection evidence，不是 Heritrix BDB frontier、完整 request queue dump、worker ownership truth 或持久队列真相。
- 测试：`test_next_decision_includes_heritrix_style_frontier_queue_summary`。

### 12.55 第三轮已实现：generated run pipeline lineage summary（迭代 53）

本轮补充 OpenLineage、Apache Beam、Delta Lake Change Data Feed 和 Scrapling 四个外部项目记录，聚焦 generated crawler 的 pipeline lineage、change-feed/retention 边界和 selector drift repair。

- `docs/external-project-research/openlineage/README.md` 记录 `Job` / `Run` / `Dataset` vocabulary 如何映射到 generated run、frontier attempt、structured table 写入和 cold exports。
- `docs/external-project-research/apache-beam/README.md` 记录 `Pipeline` / `PCollection` / `PTransform` 如何作为 batch + streaming 派生任务的统一抽象；当前仅作为 vocabulary，不引入 Beam runtime。
- `docs/external-project-research/delta-lake-cdf/README.md` 记录 change feed、checkpoint/version 和 retention 对 frontier state update / cold export 的启发，避免把千亿级 state update 永久塞进热表。
- `docs/external-project-research/scrapling/README.md` 记录 adaptive selector relocation 对 generated crawler 的启发：selector artifact、DOM fingerprint、relocation confidence 和 repair evidence 应成为后续一等对象。
- `serialize_generated_script_run()` 和 `serialize_generated_script_run_summary()` 新增 `pipeline_lineage_summary.profile=openlineage-beam-inspired-generated-run-lineage-v1`，把 generated run 汇总为 job/run/input dataset/output dataset/stage graph；输入 dataset 只报告 samples / benchmark dataset 的 item count，输出 dataset 只报告 benchmark rows 和 capture kind counts，不返回 raw URL、raw field value 或 raw prompt/completion。
- `docs/script-authoring.md` 新增 selector artifact 建议，要求长期运行的站点特化脚本把 selector 当成可审查、可漂移修复的证据，而不是隐藏在 Python 内部的临时字符串。
- 测试：`test_serialize_generated_script_run_includes_compact_pipeline_lineage_summary`。

### 12.56 第三轮已实现：selector relocation summary and graph/wrapper research（迭代 54）

承接 Scrapling selector drift 记录，本轮补充 Apache Spark GraphX、AutoScraper 和 Portia/Slybot 三个外部项目记录，并把 selector relocation evidence 接入 generated run summary。

- `docs/external-project-research/apache-spark-graphx/README.md` 记录 GraphX property graph、PageRank、connected components、degree aggregation 和 Pregel-style batch graph computation 对 `topic_link_edges` / webgraph 的启发：图计算应离线产生 compact graph feature snapshot，再把 host authority、trap component、branch community yield、inlink support 等小特征供 frontier ranking 使用，不能在 `run_next()` 热路径做 raw graph traversal。
- `docs/external-project-research/autoscraper/README.md` 记录 wanted examples -> learned scraping rule 的 wrapper-induction 路线，为 Generated Spec v1 后续从“直接生成 Python”升级到“样例诱导 selector artifact / extraction rule”提供参照。
- `docs/external-project-research/portia-slybot/README.md` 记录 annotated spider / visual rule artifact lineage，强调人工标注、LLM 推断、样例诱导和 runtime relocation 都应统一落成可审查 extraction rule artifact。
- `serialize_generated_script_run()` 和 `serialize_generated_script_run_summary()` 新增 `selector_relocation_summary.profile=scrapling-inspired-selector-relocation-summary-v1`，从 trial result 或 result payload 的 `selector_relocation_evidence` 聚合 relocation trial count、evidence count、bounded fields、decision counts、similarity buckets、candidate count total、accepted / needs-review / rejected counts。
- selector relocation summary 不返回 raw URL、raw DOM snapshot、raw text 或 raw field value；当前只是 compact summary，不自动采用 selector relocation、不自动 promotion，也不是 selector relocation runtime。
- 测试：`test_serialize_generated_script_run_includes_selector_relocation_summary_without_raw_values`。

### 12.56b 第三轮已实现：AutoScraper-style benchmark example repair feedback（迭代 54b）

承接 AutoScraper wanted examples -> learned scraping rule 的外部项目记录，本轮先把样例诱导信号接入 benchmark scoring 与 Generated Spec repair feedback，但不训练 learned selector model。

- `docs/external-project-research/autoscraper/README.md` 追加本轮落地记录：benchmark case `metadata.wanted_examples`、`metadata.negative_examples` 和 `metadata.field_examples` 会被转成 compact example fingerprints。
- `score_evaluation_against_benchmark_cases()` 会输出 `benchmark_expectation.example_expectations.profile=autoscraper-inspired-benchmark-example-expectations-v1`，只包含 field、source、digest prefix 和计数，不复制 raw example value。
- `build_evaluation_repair_feedback()` 会在失败 benchmark trial 中聚合这些 example expectations，输出 `benchmark_example_failed_trial_count` 和 `example_repair_directives.profile=autoscraper-inspired-generated-example-repair-v1`，供下一轮 `generate_spec(..., previous_evaluation_failures=[...])` 修正 selector artifact / save policy。
- limitations 明确包含 `not_raw_example_values`、`not_raw_urls` 和 `not_selector_model`；该路径仍不是 AutoScraper learned rule、不会自动采用 selector、不会自动 promotion。
- 测试：`test_score_evaluation_against_benchmark_cases_adds_compact_example_expectations_without_raw_values`、`test_build_evaluation_repair_feedback_aggregates_benchmark_examples_without_raw_values`。

### 12.56c 第三轮已实现：selector drift repair feedback enters Generated Spec loop（迭代 54c）

承接 Scrapling adaptive selector relocation 与 Robula+ robust locator research，本轮把 trial-level selector drift evidence 从 run summary / repair-plan planning 面推进到 workflow-level Generated Spec repair loop。

- `docs/external-project-research/scrapling/README.md` 和 `docs/external-project-research/robula-plus/README.md` 追加本轮落地记录：selector drift repair feedback 是 compact Generated Spec repair input，不是 runtime relocation engine 或 auto-promotion。
- `build_evaluation_repair_feedback()` 现在会读取 trial result 顶层或 `result.selector_relocation_evidence`；只有 decision 为 `needs_review` 或 `rejected` 的 evidence 会输出 `selector_drift_failed_trial_count` 和 `selector_drift_repair_directives.profile=scrapling-robula-inspired-generated-selector-drift-repair-v1`，`accepted` relocation 仍只作为 observation，不触发 repair。
- selector drift directive 只聚合字段名、decision counts、similarity buckets、candidate count total 和 field profiles；不返回 raw selector、raw DOM、raw URL、raw text 或 raw field value。
- workflow-level evaluation repair cycle 会把该 feedback 累计传入后续 `generate_spec(..., previous_evaluation_failures=[...])`，让模型先修 selector artifact，再考虑无关 extraction 逻辑变化。
- limitations 明确包含 `compact_selector_drift_only`、`not_selector_relocation_runtime`、`not_auto_selector_promotion`、`raw_selectors_not_returned`、`raw_dom_not_returned`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`。
- 测试：`test_build_evaluation_repair_feedback_aggregates_selector_drift_without_raw_values`、`test_generated_workflow_retries_generated_spec_with_selector_drift_repair_feedback`。

### 12.57 第三轮已实现：Label Studio-style topic review task export（迭代 55）

承接 Hyphe 的 human-in-the-loop corpus boundary 和 Label Studio 的 task / prediction / preannotation workflow，本轮把 topic frontier review queue 暴露成可导出的标注任务窗口。

- `docs/external-project-research/label-studio/README.md` 记录 Label Studio task JSON、`data`、`predictions`、`model_version`、`score` 和 `result` 对 WebArchiver topic review 的启发。
- 新增 `TopicReviewService.export_label_studio_tasks()` 和 `GET /api/topic-review/label-studio/tasks`，返回 `label-studio-inspired-topic-review-task-export-v1`。
- export 会读取 active topic scorer version，把 review queue item 转为 task：`data` 只包含 `url_id`、URL 和 review reason；`predictions` 用当前 scorer version、topic score 和 suggested label 生成 preannotation；`meta` 只放 compact score evidence，包括 crawl status、topic/uncertainty/priority score、score breakdown 和 raw content inclusion flags。
- export 使用 `limit + 1` probe 输出 `task_limit`、`task_count` 和 `task_truncated`，避免十亿级 frontier 下把有限 review window 误认为完整待审 URL 集合。
- 当时 limitations 明确不是 Label Studio API sync、不是 annotation import，不包含 raw HTML 或 raw page text；迭代 58 已补齐显式 annotation import endpoint，后续仍需要 review QA summary。
- 测试：`test_label_studio_task_export_wraps_review_queue_with_preannotations` 和 `test_topic_review_label_studio_tasks_endpoint_returns_export`。

### 12.58 第三轮已实现：topic graph feature snapshot（迭代 56）

承接 Apache Spark GraphX 和 Common Crawl Web Graphs 调研，本轮把 `topic_link_edges` 从“可导出的 arc stream”推进到“可观察的离线图特征快照”。

- 新增 `docs/external-project-research/common-crawl-webgraphs/README.md`，记录 Common Crawl host/domain web graph、reverse domain notation、web graph statistics 和 URL edge stream / host-domain aggregate graph / frontier hot queue 分层的启发。
- `docs/external-project-research/apache-spark-graphx/README.md` 增加本轮落地记录：当前只是 bounded feature preview，不引入 Spark runtime。
- 新增 `build_topic_graph_feature_snapshot()` 和 `GET /api/topic-review/topic-graph-feature-snapshot`，返回 `graphx-inspired-topic-link-graph-feature-snapshot-v1`。
- 新增 `build_topic_graph_host_domain_feature_profile()` 和 `GET /api/topic-review/topic-graph-host-domain-feature-profile`，返回 `commoncrawl-inspired-topic-link-host-domain-feature-profile-v1`。该 profile 从 bounded `topic_link_edges` URL-ID arcs join 当前 `urls` / `full_domains` / `apex_domains` metadata，汇总 host/domain vertex count、usable/missing edge count、observation total、max topic score、host/domain target fan-in 和 source fan-out preview；preview row 只返回 `host_hash_prefix` 或 `domain_hash_prefix`、in/out degree、observation count 和 max topic score，不返回 raw URL、raw host、raw domain、anchor 或 surrounding text。`frontier_learning_contract.hot_path_graph_traversal=false`，future ranking 只能消费 precomputed compact host/domain graph features；limitations 明确 `not_persisted_host_domain_graph_table`、`not_pagerank`、`not_harmonic_centrality`、`not_connected_components`、`not_live_frontier_ranking` 和 `not_strategy_activation`。测试：`test_build_topic_graph_host_domain_feature_profile_summarizes_aggregates_without_raw_keys`、`test_topic_review_topic_graph_host_domain_feature_profile_endpoint_delegates_to_graph_helper`。
- snapshot 对 `topic_link_edges` 做 `limit + 1` bounded 读取，输出 edge count、vertex count、source / target vertex count、observation total、max topic score、bounded target fan-in 和 bounded source fan-out。
- feature output schema 只包含 `in_degree` / `out_degree`、`observation_count` 和 `max_topic_score` 这类 compact ID-based feature；不返回 raw URL，不执行 PageRank / connected components，不接入 live frontier ranking。
- limitations 明确当前是 bounded snapshot，不是 Spark GraphX runtime、不是 PageRank、不是 connected components、不是 live frontier ranking。
- 测试：`test_build_topic_graph_feature_snapshot_summarizes_bounded_graph_without_urls` 和 `test_topic_review_topic_graph_feature_snapshot_endpoint_delegates_to_graph_helper`。

### 12.59 第三轮已实现：precomputed graph feature scoring evidence（迭代 57）

承接迭代 56 的 graph feature snapshot，本轮把 graph feature 从“只读诊断”推进到“可审计 scoring input”，但仍不把 graph traversal 放进 live frontier 热路径。

- `score_topic_link_with_parameters()` 新增 keyword-only `graph_features` 参数，调用方可以传入预计算 compact graph feature。
- 默认 scorer 参数新增 `graph_inlink_bonus_cap=0`，所以未显式启用 graph cap 时，现有 scorer 行为和 feature log 不变。
- 当参数显式设置 `graph_inlink_bonus_cap` 且 `graph_features.target` 中有 `target_url_id`、`in_degree`、`observation_count` 和 `max_topic_score` 时，scorer 会计算 bounded `graph_inlink_bonus`，并把 `graph_feature_version` 和 `graph_priority_adjustment.profile=graphx-inspired-topic-link-graph-priority-adjustment-v1` 写入 feature log。
- `graph_priority_adjustment` 只保留 target URL id、in-degree、observation count、max topic score、bonus、cap 和 `raw_url_persisted=false`；即使输入中带有 raw URL，也不会复制到 feature log。
- 该改动仍只是 precomputed feature evidence，不读取 `topic_link_edges`、不执行 PageRank / connected components、不直接接入 `run_next()`。
- 测试：`test_score_topic_link_applies_precomputed_graph_feature_evidence_without_raw_urls`。

### 12.60 第三轮已实现：Label Studio annotation import loop（迭代 58）

承接迭代 55 的 Label Studio-style topic review task export，本轮补齐 reviewed annotation 回流路径，让 human-in-the-loop review 不再停在单向导出。

- `docs/external-project-research/label-studio/README.md` 追加 annotation import 落地记录：从 task / annotation payload 解析 URL id、reviewer identity、annotation id、choice label、prediction model version / score / label，并计算 agreement status。
- 新增 `TopicReviewService.import_label_studio_annotation()` 和 `POST /api/topic-review/label-studio/annotations/import`，profile 为 `label-studio-inspired-topic-review-annotation-import-v1`。
- import 复用既有 `record_page_label()`，所以会追加 `topic_page_labels`，按 strong / weak / irrelevant 更新 `topic_frontier_states`，并写入 append-only `frontier_learning_events`，避免形成第二套人工标注事实源。
- evidence 只保留 task id、annotation id、review reason、model version、model score、model label 和 `agreed` / `disagreed` / `no_prediction`，不复制 raw URL、raw HTML 或 page text。
- `export_label_studio_tasks()` 的 limitations 从 `not_annotation_import` 更新为 `annotation_import_requires_posted_task_payload`，明确当前仍不是 Label Studio API sync，也不做远程 annotation pull。
- 测试：`test_import_label_studio_annotation_records_label_with_disagreement_evidence`、`test_topic_review_label_studio_annotation_import_endpoint_returns_result` 和既有 export contract test。

### 12.61 第三轮已实现：topic review QA summary（迭代 59）

承接迭代 58 的 annotation import，本轮把人工 review loop 从“能导入”推进到“能观察质量”。大规模 active learning 中，operator 需要知道待审 backlog 是否变老、模型建议是否经常被接受、哪里还有高影响 pending item，而不是只看 raw queue。

- `docs/external-project-research/label-studio/README.md` 追加 review QA summary 落地记录。
- 新增 `TopicReviewService.review_qa_summary()` 和 `GET /api/topic-review/review-qa-summary`，profile 为 `label-studio-inspired-topic-review-qa-summary-v1`。
- summary 使用 bounded review queue probe 和 recent label window，输出 `pending_review`、`recent_labels` 和 `annotation_agreement` 三类 compact signal。
- `pending_review.high_impact_pending` 只返回 URL id、topic / uncertainty / priority score、review reason 和 pending age，不返回 raw URL；`annotation_agreement` 从 annotation import evidence 中统计 `agreed` / `disagreed` / `no_prediction` 和 model-suggested-label acceptance rate。
- limitations 明确这是 bounded recent window，不是完整 label audit，也不返回 raw URLs 或 page text。
- 测试：`test_review_qa_summary_reports_backlog_and_annotation_agreement_without_urls` 和 `test_topic_review_review_qa_summary_endpoint_returns_summary`。

### 12.62 第三轮已实现：frontier graph feature audit summary（迭代 60）

承接迭代 56-57 的 topic graph feature snapshot 和 precomputed graph feature scoring evidence，本轮把 graph feature evidence 接入 frontier decision item 的可观察面，但仍不在 `run_next()` 热路径查询 graph table。

- `docs/external-project-research/common-crawl-webgraphs/README.md` 和 `docs/external-project-research/apache-spark-graphx/README.md` 追加 frontier audit 落地记录。
- `FrontierRunner._serialize_decision_item()` 会在 `frontier_state.metadata_json.topic_feature_log.graph_priority_adjustment` 存在时，输出 `graph_feature_audit_summary.profile=graphx-inspired-frontier-graph-feature-audit-summary-v1`。
- summary 只白名单保留 graph feature version、target URL id、in-degree、observation count、max topic score、bonus、cap、matched graph signal 和 `raw_url_persisted=false`；即使内部 evidence 有 raw URL，也不会返回。
- limitations 明确 `precomputed_feature_only`、`no_live_graph_traversal`、`raw_url_not_returned`，保持 GraphX/Common Crawl webgraph 启发下的离线图特征 + 在线轻量 audit 边界。
- 测试：`test_frontier_decision_item_includes_precomputed_graph_feature_audit_without_raw_urls`。

### 12.63 第三轮已实现：Generated Spec selector artifacts（迭代 61）

承接 Scrapling adaptive selector relocation、AutoScraper wrapper induction 和 Portia/Slybot annotated spider research，本轮把 selector 从“脚本里的字符串”推进到 Generated Spec v1 的一等 artifact。

- `docs/external-project-research/scrapling/README.md`、`autoscraper/README.md` 和 `portia-slybot/README.md` 追加 selector artifact contract 落地记录；`docs/script-authoring.md` 明确 `extraction_spec.selector_artifacts` 会编译为 template hints。
- 新增 `SelectorArtifactSpec`，字段包括 field、primary selector、fallback selectors、DOM region、selector fingerprint、confidence threshold 和 relocation strategy。
- `ExtractionSpec` 现在包含 `selector_artifacts`，并校验 artifact field 必须指向已声明 extraction field，避免 selector repair evidence 指向不存在字段。
- `GeneratedSpecV1.review_summary()` 新增 selector artifact summary：artifact count、字段列表、relocation strategies 和平均 confidence threshold；`compile_generated_spec_to_script_plan()` 会输出 `template_hints.generated_spec_selector_artifacts`。
- 该改动仍不是 selector relocation runtime、AutoScraper learned model 或 visual annotation UI；它先提供可审查、可版本化、可修复的 selector artifact contract。
- 测试：`test_generated_spec_v1_accepts_selector_artifacts_for_declared_fields` 和 `test_generated_spec_v1_rejects_selector_artifact_for_unknown_field`。

### 12.64 第三轮已实现：generated run selector artifact summary（迭代 62）

承接迭代 61 的 `extraction_spec.selector_artifacts`，本轮把 selector artifact contract 接到 generated run operator summary，避免 artifact 只存在于 compiled plan 深层 JSON 中。

- `docs/external-project-research/scrapling/README.md` 追加 generated-run selector artifact summary 落地记录。
- `serialize_generated_script_run()` 和 `serialize_generated_script_run_summary()` 会从 `compiled_script_plan.template_hints.generated_spec_selector_artifacts`、`generation_plan.template_hints` 或 `extraction_schema.selector_artifacts` 读取 selector artifact payload。
- 新增 `selector_artifact_summary`，只返回 artifact count、field count、fields、DOM regions、relocation strategies、fallback selector count、selector fingerprint count 和 average confidence threshold。
- summary 不返回 raw selector 字符串、raw DOM 或 raw page text，让 operator 能筛选 selector-artifact coverage，又不会把站点 DOM 规则扩散到列表摘要。
- 测试：`test_generated_script_run_summary_reads_generated_spec_compiled_plan_quality_metadata` 扩展覆盖 selector artifact summary，并断言 raw selector 不进入 summary。

### 12.65 第三轮已实现：content-addressed immutable write policy audit（迭代 63）

承接 WARC revisit records、payload digest index、artifact deletion plan 和 reference profile，本轮补齐 content-addressed artifact 生命周期中的不可变写入策略诊断。

- `docs/external-project-research/warc-revisit-records/README.md` 追加 immutable write policy audit 落地记录，明确它是 WARC revisit / digest-addressed payload lifecycle 的 metadata-only 诊断，而不是 payload byte compare 或 object-lock 验证。
- 新增 `artifact_storage_immutable_write_policy_audit()`，profile 为 `content-addressed-artifact-immutable-write-policy-audit-v1`。
- audit 读取 active GET/POST artifact metadata 和 bounded storage key listing，统计 artifact row count、content-addressed row count、malformed content-addressed key、DB `content_hash` 与 path digest mismatch、重复 storage path reference，以及存储列表里的 malformed content-addressed namespace key。
- 输出只包含 storage key、artifact kind、digest metadata、计数和 bounded examples；不读取 payload bytes、不删除对象、不返回 raw URL 或 page text。
- `immutable_write_policy` 明确本地 backend 对既有 content-addressed key 应复用不覆盖，S3 backend 应使用 conditional put (`IfNoneMatch="*"`)，与已有 backend immutability tests 对齐。
- limitations 明确 `metadata_only`、`payload_bytes_not_read`、`no_delete_operations`、`not_object_lock_verification`、`not_payload_byte_compare` 和 `bounded_sample_only`。
- 测试：`test_artifact_storage_immutable_write_policy_audit_reports_metadata_only_key_risks`。

### 12.66 第三轮已实现：immutable write policy audit operator entrypoints（迭代 64）

承接迭代 63 的 application-level audit，本轮把 content-addressed immutable write policy 诊断接入 operator 可用入口，避免只停留在内部 helper。

- 新增 HTTP endpoint `GET /api/captures/artifact-storage-immutable-write-policy-audit`，query 参数包含 `prefix` 和 `limit`，返回 `content-addressed-artifact-immutable-write-policy-audit-v1`。
- 新增 CLI flag `storage-audit --immutable-write-policy-audit`，同样支持 `--prefix` 和 `--limit`，并与 `--delete`、`--deletion-plan`、`--reference-profile`、`--approve-plan`、`--approval-status` 互斥。
- `docs/operator-quickstart.md` 补充 CLI 示例、HTTP endpoint 列表和 profile 说明，强调它只返回 bounded metadata examples，不读取 payload bytes、不验证 object lock、不执行删除。
- `docs/external-project-research/warc-revisit-records/README.md` 追加 operator entrypoint 记录，把该 audit 放进 WARC revisit / content-addressed payload lifecycle 的维护流程。
- 测试：`test_artifact_storage_immutable_write_policy_audit_route_returns_metadata_only_audit`、`test_main_storage_audit_immutable_write_policy_audit_prints_report_and_closes_session` 和两个 CLI mutual-exclusion tests。

### 12.67 第三轮已实现：paged immutable write policy audit（迭代 65）

承接迭代 63-64，本轮把 immutable write policy audit 从一次性 storage listing 扩展为 page-scoped scan，面向十亿级对象桶的滚动维护。

- 新增 `artifact_storage_immutable_write_policy_audit_page()`，profile 为 `content-addressed-artifact-immutable-write-policy-audit-page-v1`。
- page audit 使用 backend `list_keys_page(prefix, limit, cursor)`，只读取当前页 storage keys；DB 侧只按当前页 key 查询 active GET/POST artifact rows，避免为了检查一页对象而加载全部 artifact metadata。
- 输出包含 `page_cursor`、`page_limit`、`next_cursor`、`has_more`、page-scoped stored key count、artifact row count、digest path mismatch、duplicate storage path reference 和 malformed stored key examples。
- limitations 增加 `page_scope_only`，明确它不是跨页一致快照，也不会发现当前页之外的 DB malformed key；仍不读取 payload bytes、不执行删除、不验证 object lock。
- HTTP `GET /api/captures/artifact-storage-immutable-write-policy-audit` 支持 `paged=true&cursor=...`；CLI `storage-audit --immutable-write-policy-audit --page --cursor ...` 调用同一 page audit。
- 测试：`test_artifact_storage_immutable_write_policy_audit_page_uses_paged_storage_and_candidate_rows`、`test_artifact_storage_immutable_write_policy_audit_route_forwards_page_cursor` 和 `test_main_storage_audit_immutable_write_policy_audit_page_prints_report_and_closes_session`。

### 12.68 第三轮已实现：S3 Inventory-inspired artifact storage audit plan（迭代 66）

承接迭代 63-67 的 content-addressed storage lifecycle，本轮补充 Amazon S3 Inventory / Batch Operations 外部调研，并把“离线对象清单 + DB active reference join”的大规模维护边界落成 capacity diagnostic。

- 新增 `docs/external-project-research/amazon-s3-inventory/README.md`，记录 S3 Inventory daily / weekly object metadata report、CSV/ORC/Parquet output、Batch Operations manifest policy 对 WebArchiver 十亿级 artifact object audit 的启发。
- 新增 `artifact_storage_inventory_audit_plan()`，profile 为 `s3-inventory-inspired-artifact-storage-inventory-audit-plan-v1`。
- plan 估算 expected object count、average key bytes、inventory row bytes、inventory scan bytes 和 per-shard object count；默认 `preferred_format=parquet`，supported formats 为 parquet / orc / csv。
- `required_inventory_fields` 明确 bucket、key、size、last modified、etag/checksum 和 storage class；`offline_audit_join` 明确 inventory manifest keys 与 active artifact storage paths 按 storage key join，输出 orphan candidates、malformed content-addressed keys、digest path mismatch candidates 和 duplicate storage path references。
- `batch_operation_manifest_policy` 明确 delete manifest 只能来自 approved inventory join output，必须绑定 deletion plan digest 和 latest approval，不能从 inventory 直接删除。
- 新增 HTTP `GET /api/captures/artifact-storage-inventory-audit-plan` 和 CLI `storage-audit --inventory-audit-plan`；两者都是 capacity plan，不读 storage、不查 DB、不执行删除。
- 测试：`test_artifact_storage_inventory_audit_plan_describes_offline_inventory_join`、`test_artifact_storage_inventory_audit_plan_rejects_invalid_capacity_inputs`、`test_artifact_storage_inventory_audit_plan_route_returns_capacity_plan` 和 `test_main_storage_audit_inventory_audit_plan_prints_report_and_closes_session`。

### 12.69 第三轮已实现：Label Studio scorer drift summary（迭代 67）

承接迭代 58-61 的 Label Studio annotation import 和 review QA summary，本轮把 human-in-the-loop feedback 进一步按 scorer/model version 汇总，帮助 operator 判断某个 scorer version 的近期人工接受率是否下降。

- `docs/external-project-research/label-studio/README.md` 追加 scorer drift summary 落地记录，强调使用 preannotation 的 `model_version` / `model_label` / `model_score` / agreement evidence。
- 新增 `TopicReviewService.scorer_drift_summary()` 和 `GET /api/topic-review/scorer-drift-summary`，profile 为 `label-studio-inspired-topic-scorer-drift-summary-v1`。
- summary 从最近 `topic_page_labels.evidence_json` 读取 annotation import evidence，按 `model_version` 汇总 label count、model suggested label count、agreement counts、accepted count、acceptance rate、average model score、human label counts 和 model label counts。
- 输出不返回 raw URL、raw HTML 或 page text；limitations 明确 `bounded_recent_window_only`、`annotation_import_evidence_only`、`not_statistical_significance_test` 和 `not_automatic_model_promotion`。
- 该 summary 不创建 learning run、不自动激活 scorer，只作为 active learning / scorer maintenance 的 operator 观察面。
- 测试：`test_scorer_drift_summary_groups_recent_annotation_agreement_by_model_version_without_urls` 和 `test_topic_review_scorer_drift_summary_endpoint_returns_summary`。

### 12.70 第三轮已实现：generated selector drift scorecard（迭代 68）

承接 Scrapling adaptive selector relocation research、Generated Spec selector artifacts 和 generated run selector relocation summary，本轮把 selector drift 从单 run 摘要推进到 recent-run operator scorecard。

- `docs/external-project-research/scrapling/README.md` 追加 generated selector drift scorecard 落地记录，明确它是 compact observability surface，不是 runtime relocation engine。
- 新增 `GeneratedScriptRunService.selector_drift_scorecard()` 和 `GET /api/generated-scripts/selector-drift-scorecard`，profile 为 `scrapling-inspired-generated-selector-drift-scorecard-v1`。
- scorecard 聚合最近 generated runs 的 `selector_artifact_summary` 与 `selector_relocation_summary`，输出 selector artifact / fingerprint / fallback selector counts、relocation run / trial / evidence / candidate counts、decision counts、similarity buckets 和 bounded field profiles。
- `field_profiles` 只返回字段级 compact 热点，并用 `field_profile_limit`、`field_profile_count`、`field_profile_total_count` 和 `field_profile_truncated` 标明边界；relocation evidence 来自 run summary 级聚合，不是 raw DOM relocation store。
- limitations 明确 `compact_scorecard_only`、`not_selector_relocation_runtime`、`not_auto_selector_promotion`、`raw_selectors_not_returned`、`raw_dom_not_returned`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`。
- 该 endpoint 不返回 raw selector、raw DOM、raw URL 或 raw field value，也不会自动采用 fallback selector 或晋升脚本；它只用于 selector drift 观察和后续 repair review 排序。
- 测试：`test_selector_drift_scorecard_aggregates_artifacts_and_relocation_without_raw_selectors` 和 `test_list_selector_drift_scorecard_returns_recent_compact_profile`。

### 12.71 第三轮已实现：selector drift repair plan batch（迭代 69）

承接 Scrapling selector drift scorecard，本轮补充 Robula+ robust XPath / locator research，并把 selector drift 从“可观察”推进到 generated repair plan 的 compact reask batch。

- 新增 `docs/external-project-research/robula-plus/README.md`，记录 robust locator generation 对长期 AI 生成爬虫的启发：selector 维护成本应被建模为一等 repair input，而不是等脚本整体重写。
- `GET /api/generated-scripts/repair-plan` 现在会读取 `_selector_drift_scorecard()`；当 relocation decision 出现 `needs_review` 或 `rejected` 时，按 bounded field profile 增加 `batch_type=selector_drift`、`instruction_kind=repair_selector_artifact` 的 repair batch。
- 只有 selector drift evidence 的窗口也会把 `plan_status` 置为 `ready`，并按 run id 把 selector drift candidate 与 validation / runtime / storage-policy candidate 去重后纳入 `reask_candidate_count`，避免 selector artifact 漂移被误判为没有 repair 候选或与其它 repair 候选互相覆盖。
- selector drift batch 只返回字段名、run count、priority 和 instruction kind；不返回 raw selector、raw DOM、raw URL、raw field value 或 relocated text。
- plan limitations 在存在 selector drift batch 时追加 `not_selector_relocation_runtime`、`not_auto_selector_promotion`、`raw_selectors_not_returned` 和 `raw_dom_not_returned`，明确它不自动采用 relocated selector 或晋升脚本。
- 测试：`test_generated_repair_plan_batches_selector_drift_without_raw_payloads` 和 `test_generated_repair_plan_counts_distinct_selector_and_validation_reask_candidates`。

### 12.72 第三轮已实现：topic scorer promotion risk profile（迭代 70）

承接 River / Evidently / Label Studio 的 topic scorer maintenance surface，本轮补充 Vowpal Wabbit online learning / contextual bandit research，把 scorer promotion 前的 logged-feedback 风险做成只读诊断。

- 新增 `docs/external-project-research/vowpal-wabbit/README.md`，记录 contextual bandit / logged feedback 对 focused crawler 的启发：frontier scorer promotion 不能只看训练报告，还要看已经选择过的 branch yield 反馈和 exploration / evaluation 边界。
- 新增 `TopicLearningService.scorer_promotion_risk_profile()` 和 `GET /api/topic-review/scorer-promotion-risk-profile`，profile 为 `vowpal-wabbit-inspired-topic-scorer-promotion-risk-profile-v1`。
- profile 聚合最近 `topic_scorer_versions` 与同版本 `branch_yield_metrics`，输出 activation decision、false-positive regression、parameter drift、branch metric count、selected count、positive / low-yield branch metric count、average yield score 和 `promotion_status`。
- `promotion_status` 只用于人工 review：`review_candidate` 表示 activation report 和 branch yield 暂无明显风险，`needs_branch_yield_review` 表示缺少 branch feedback，`blocked` 表示 false-positive regression、parameter drift 或 low branch yield 风险。
- 输出不返回 raw URL、host/path scope key、anchor、surrounding text 或完整 branch key；limitations 明确 `not_online_ab_test`、`not_counterfactual_policy_evaluation` 和 `not_automatic_scorer_activation`。
- 测试：`test_scorer_promotion_risk_profile_combines_activation_and_branch_yield_without_raw_keys` 和 `test_topic_review_scorer_promotion_risk_profile_endpoint_returns_profile`。

### 12.72a.1 第三轮已实现：frontier exploration policy profile（迭代 70a.1）

承接 Vowpal Wabbit contextual bandit 研究，本轮新增 Open Bandit Pipeline 研究记录，把 frontier 调度的 exploration / exploitation 和 logged feedback readiness 做成只读 compact profile。目标不是上线 bandit runtime，而是先让后续 off-policy evaluation 所需的 context/action/reward/action probability 边界清楚。

- 新增 `docs/external-project-research/open-bandit-pipeline/README.md`，记录 OBP 的 logged bandit feedback / off-policy evaluation 模块和 VW contextual bandit 输入形状对 frontier decision audit 的启发。
- 新增 `TopicLearningService.frontier_exploration_policy_profile()` 和 `GET /api/topic-review/frontier-exploration-policy-profile`，响应 `open-bandit-vowpal-inspired-frontier-exploration-policy-profile-v1`。
- profile 从 bounded recent `frontier_decision_audits` 和 `branch_yield_metrics` 生成 selection mode counts、topic score buckets、uncertainty buckets、strategy version counts、exploration rate、logged-feedback coverage、branch yield summary 和 `policy_adjustment`。
- `logged_bandit_feedback_shape` 明确 context/action/reward/action_probability 字段；当前 limitations 保留 `not_runtime_bandit_policy`、`not_counterfactual_policy_evaluation`、`deterministic_selected_action_probability_only`、`not_exploration_probability_logger`、`not_automatic_strategy_activation`、`raw_urls_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_exploration_policy_profile_summarizes_logged_decisions_without_raw_urls_or_branch_keys`、`test_topic_review_frontier_exploration_policy_profile_endpoint_returns_profile` 和 invalid input 400 覆盖。

### 12.72a.2 第三轮补强：frontier logged bandit feedback capacity plan（迭代 70a.2）

承接 frontier exploration policy profile，本轮继续对照 Open Bandit Pipeline logged bandit feedback / off-policy evaluation 和 Vowpal Wabbit `action:cost:probability | compact_context_features` 输入形状，把未来 OPE 需要的 frontier decision feedback log 做成只读容量与 contract plan。目标仍不是上线 bandit runtime，而是先约束千亿级 decision log、candidate action sample、reward join 和 policy evaluation row 的 compact 形状。

- 新增 `TopicLearningService.frontier_logged_bandit_feedback_capacity_plan()` 和 `GET /api/topic-review/frontier-logged-bandit-feedback-capacity-plan`，响应 `open-bandit-vowpal-inspired-frontier-logged-bandit-feedback-capacity-plan-v1`。
- plan 的 `feedback_model` 为 `compact_context_action_reward_propensity_rows`，按 `expected_decision_count`、`logged_feedback_sample_rate`、`average_feedback_row_bytes`、`candidate_action_log_rate`、`average_candidate_actions_per_decision`、`average_candidate_action_row_bytes`、`average_reward_join_row_bytes`、`retained_policy_count`、`average_policy_eval_row_bytes` 和 `shard_count` 估算 logged feedback rows、candidate action rows、policy evaluation rows、feedback/reward/candidate/action-policy bytes、总 GiB/TiB 与 per-shard sizing。
- `logged_feedback_row_shape` 只保留 decision day/shard/id、topic/uncertainty/branch/host/ready bucket、strategy/scorer version、selected URL id、candidate set digest、behavior policy id、`action_probability` 和 delayed reward buckets，并声明 raw URL、raw page text 与 raw branch scope key 不进入 compact log。
- `ope_contract` 明确 `behavior_policy_required=true`、`action_probability_required=true`、Open Bandit Pipeline feedback keys、VW example shape 和 delayed reward join；`runtime_mapping.current_sources` 是 `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics`。
- 当前 gaps 明确为 `selected_runtime_action_probability_logged_as_deterministic_propensity_only`、`historical_decisions_may_lack_action_probability`、`candidate_action_set_compact_profile_only`、`candidate_action_set_not_materialized` 和 `reward_join_compact_profile_only`；limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_bandit_policy`、`not_logged_bandit_export_job`、`not_counterfactual_policy_evaluation`、`not_exploration_probability_logger`、`not_full_candidate_action_export_job`、`not_materialized_candidate_action_table`、`not_point_in_time_correct_reward_export_job`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_logged_bandit_feedback_capacity_plan_sizes_compact_ope_rows`、`test_frontier_logged_bandit_feedback_capacity_plan_rejects_invalid_inputs`、`test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_returns_plan` 和 `test_topic_review_frontier_logged_bandit_feedback_capacity_plan_endpoint_rejects_invalid_inputs`。

### 12.72a.3 第三轮补强：frontier deterministic behavior-policy propensity logging（迭代 70a.3）

承接 Metarank readiness profile 暴露的 logged-feedback runtime gap，本轮把 selected frontier decision audit 补齐为 compact deterministic behavior-policy propensity evidence。目标不是上线随机 exploration policy，而是让 selected runtime decisions 先具备 OBP / VW / Metarank 后续 offline join 所需的行为策略概率字段。

- `_record_decision_audit()` 会在 selected decision 的 `decision_json.logged_bandit_feedback.profile=open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1` 写入 `frontier_runtime_deterministic_policy` metadata。
- metadata 只包含 `behavior_policy_id`、`behavior_policy_kind=deterministic_best_first`、`action_probability=1.0`、`selection_probability=1.0`、`propensity_model=deterministic_selected_action_probability`、selected URL integer id、candidate action count/rank、candidate set hash prefix 和 explicit limitations，不复制 raw URL、raw page text 或 raw branch scope key。
- no-action / no-eligible decision 不写 `action_probability`、`selection_probability` 或 `logged_bandit_feedback`，避免把未选择动作误报为 logged bandit feedback。
- remaining gaps 仍是 `historical_decisions_may_lack_action_probability`、`candidate_action_set_compact_profile_only`、`candidate_action_set_not_materialized`、`reward_join_compact_profile_only` 和 `not_exploration_probability_logger`；该 metadata 是 deterministic propensity，不是 exploration probability、counterfactual policy evaluation、candidate action export、point-in-time reward export、online trainer 或 automatic strategy activation。
- 测试：`test_run_next_records_success_decision_audit`、`test_record_decision_audit_uses_frontier_strategy_audit_policy_candidate_snapshot_limit`、`test_run_next_blocks_host_when_budget_is_at_allowed_concurrency`、`test_frontier_exploration_policy_profile_summarizes_logged_decisions_without_raw_urls_or_branch_keys`、`test_frontier_ranking_feedback_readiness_profile_summarizes_event_join_readiness_without_raw_urls` 和 documentation baseline 覆盖。

### 12.72a.4 第三轮补强：frontier reward join preview（迭代 70a.4）

承接 OBP / VW / Metarank 的 logged feedback readiness，本轮补充 Feast point-in-time feature/reward retrieval 研究记录，把 delayed reward join 从“只知道缺口存在”推进为 bounded compact preview。目标仍不是物化完整训练表，而是先让 operator 能看到 selected decision、attempt outcome、topic label 和 saved-information signal 当前能组成什么 reward row。

- 新增 `docs/external-project-research/feast/README.md`，记录 Feast point-in-time correct join / feature retrieval 对 frontier reward join 的启发。
- 新增 `TopicLearningService.frontier_reward_join_profile()` 和 `GET /api/topic-review/frontier-reward-join-profile`，响应 `feast-inspired-frontier-reward-join-profile-v1`。
- profile 从 bounded recent `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics` 生成 compact `reward_rows`；每行只保留 `decision_id`、`selected_url_id`、`attempt_id`、`topic_label_id`、`behavior_policy_id`、`action_probability_present`、topic label bucket、capture success bucket、saved-information bucket 和 final reward bucket，不复制 raw URL、raw page text 或 raw branch scope key。
- `reward_join` 汇总 `join_status`、blockers、decision-to-attempt / decision-to-label join rates、logged-feedback coverage、reward bucket counts 和 branch reward summary；`point_in_time_contract` 明确 `entity_key=selected_url_id`、`event_time=frontier_decision_audits.created_at` 和 `reward_observed_after_decision=true`。
- limitations 明确 `compact_profile_only`、`bounded_recent_decisions_only`、`not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_reward_join_profile_returns_compact_reward_rows_without_raw_urls`、`test_frontier_reward_join_profile_rejects_invalid_limit`、`test_topic_review_frontier_reward_join_profile_endpoint_returns_profile`、`test_topic_review_frontier_reward_join_profile_endpoint_rejects_invalid_limit`、route mount 和 documentation baseline 覆盖。

### 12.72a.5 第三轮补强：frontier candidate action profile（迭代 70a.5）

承接 OBP action set、VW compact action-dependent feature 和 Metarank ranking event 边界，本轮把 candidate action set 从“只在 audit snapshot 中存在”推进为 bounded compact profile。目标不是物化完整 candidate-action 表，而是让 operator 能看到 selected decision 的候选动作、rank、status、hash 和 logged-feedback coverage，且不泄露 raw URL。

- 新增 `TopicLearningService.frontier_candidate_action_profile()` 和 `GET /api/topic-review/frontier-candidate-action-profile`，响应 `open-bandit-metarank-inspired-frontier-candidate-action-profile-v1`，source 为 `frontier_decision_audits_candidate_snapshots_logged_feedback_metadata`。
- profile 从 bounded recent `frontier_decision_audits.decision_json.candidate_snapshot.items` 和 `decision_json.logged_bandit_feedback.candidate_set_hash_prefix` 生成 compact `candidate_action_rows`。
- 每行只保留 `decision_id`、`selected_url_id`、`candidate_url_id`、`candidate_frontier_id`、`candidate_rank`、`candidate_status`、selected flag、`candidate_set_hash_prefix`、behavior policy id、action probability presence、topic / uncertainty / priority buckets 和 suppression bucket，不返回 raw URL、raw page text 或 raw branch scope key。
- `candidate_action_profile` 汇总 snapshot coverage、logged-feedback coverage、selected row coverage、status / topic / uncertainty bucket counts；status 为 `candidate_action_profile_ready` 或 `needs_more_candidate_action_evidence`，blockers 包含 `candidate_action_snapshot_missing`、`logged_feedback_metadata_missing` 和 `candidate_set_hash_missing`。
- `candidate_action_contract` 明确 action set source、candidate set digest source、`join_key=decision_id_plus_candidate_url_id`、`position_field=candidate_rank` 和 `selected_action_field=selected`。
- limitations 明确 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_candidate_snapshot_only`、`not_materialized_candidate_action_table`、`not_full_candidate_action_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_candidate_action_profile_returns_compact_rows_without_raw_urls`、`test_frontier_candidate_action_profile_rejects_invalid_limit`、`test_topic_review_frontier_candidate_action_profile_endpoint_returns_profile`、`test_topic_review_frontier_candidate_action_profile_endpoint_rejects_invalid_limit`、route mount 和 documentation baseline 覆盖。

### 12.72a.6 第三轮补强：frontier reward training export readiness profile（迭代 70a.6）

承接 Feast point-in-time reward join、Open Bandit logged feedback 和 candidate action set 边界，本轮把“可以预览 reward row / candidate action row”推进为 bounded training export readiness profile。目标仍不是创建训练表或导出任务，而是让 operator 在导出前看到 selected decision 是否同时具备 reward、behavior policy、action probability、candidate set hash、selected candidate action 和 event-time partition evidence。

- 新增 `TopicLearningService.frontier_reward_training_export_readiness_profile()` 和 `GET /api/topic-review/frontier-reward-training-export-readiness-profile`，响应 `feast-open-bandit-inspired-frontier-reward-training-export-readiness-profile-v1`，source 为 `frontier_reward_join_and_candidate_action_profiles`。
- profile 从 bounded recent `frontier_decision_audits`、`frontier_attempts` 和 `topic_page_labels` 生成 compact `training_row_profiles`。
- 每行只保留 `decision_id`、`selected_url_id`、`decision_day`、`export_shard_id`、`behavior_policy_id`、`action_probability_present`、candidate snapshot / selected candidate action flags、`candidate_set_hash_prefix`、reward observed flag、reward bucket、topic label bucket、capture success bucket 和 saved-information bucket，不返回 raw URL、raw page text 或 raw branch scope key。
- `training_export_readiness` 汇总 `training_export_profile_ready` 或 `needs_more_training_export_evidence`、blockers、logged-feedback coverage、behavior-policy coverage、candidate snapshot coverage、selected candidate action coverage、candidate-set hash coverage、reward observed coverage、event-time coverage、reward bucket counts 和 decision-day partition counts；blockers 包含 `reward_rows_missing`、`logged_feedback_missing`、`reward_observed_missing`、`candidate_action_snapshot_missing`、`candidate_set_hash_missing` 和 `event_time_missing`。
- `training_export_contract` 明确 `entity_key=selected_url_id`、`event_time=frontier_decision_audits.created_at`、`partition_key=decision_day_plus_selected_url_id_mod_4096`、`reward_join=bounded_latest_frontier_attempt_and_topic_label_for_selected_url_id`、`candidate_action_join=decision_id_plus_selected_url_id_from_candidate_snapshot` 和 `point_in_time_correct_export_required_before_training=true`。
- limitations 明确 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_recent_attempts_only`、`bounded_recent_labels_only`、`not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_logged_bandit_export_job`、`not_full_candidate_action_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_reward_training_export_readiness_profile_returns_compact_rows_without_raw_urls`、`test_frontier_reward_training_export_readiness_profile_rejects_invalid_limit`、`test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_returns_profile`、`test_topic_review_frontier_reward_training_export_readiness_profile_endpoint_rejects_invalid_limit`、route mount 和 documentation baseline 覆盖。

### 12.72a.7 第三轮补强：frontier reward training snapshot manifest plan（迭代 70a.7）

承接 Feast point-in-time export、Open Bandit logged feedback 和 Delta-style snapshot manifest 边界，本轮把 reward training export readiness 的下一层边界收敛为 metadata-only manifest/checkpoint plan。目标不是写 Parquet/JSONL、Delta table 或 OPE training table，而是在真正 export 前先让 operator 看到 partition key、source watermark、point-in-time cutoff 和 content digest requirement。

- 新增 `TopicLearningService.frontier_reward_training_snapshot_manifest_plan()` 和 `GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan`，响应 `feast-delta-open-bandit-inspired-frontier-reward-training-snapshot-manifest-plan-v1`，source 为 `frontier_decision_audits_training_export_partition_metadata`。
- profile 只读取 bounded recent selected `frontier_decision_audits`，按 `decision_day/selected_url_id_mod_export_shard_count` 生成 bounded `manifest_entry_profiles`。
- 每个 entry 只保留 decision day、export shard id、partition key、row count、source watermark、point-in-time cutoff、behavior policy id 和 candidate-set hash presence，不返回 raw URL、raw page text 或 raw branch scope key。
- `snapshot_manifest_plan` 汇总 `snapshot_manifest_plan_ready` 或 `needs_more_snapshot_manifest_evidence`、blockers、logged-feedback coverage、candidate-set hash coverage、event-time coverage、observed shard count、decision-day partition counts 和 behavior policy counts。
- `snapshot_manifest_contract` 明确 `snapshot_key=decision_day_plus_export_shard_id`、`source_watermark=max_frontier_decision_audit_event_time_per_partition`、`point_in_time_cutoff=decision_day_end_utc_before_training_export`、checkpoint interval 和 content digest requirement。
- limitations 明确 `metadata_only`、`bounded_recent_decisions_only`、`not_runtime_export_job`、`not_snapshot_writer`、`not_delta_table`、`not_materialized_training_table`、`not_point_in_time_correct_export_job`、`not_logged_bandit_export_job`、`not_counterfactual_policy_evaluation`、`not_online_training_job`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 测试：`test_frontier_reward_training_snapshot_manifest_plan_returns_partition_metadata_without_raw_urls`、`test_frontier_reward_training_snapshot_manifest_plan_rejects_invalid_inputs`、`test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_returns_plan`、`test_topic_review_frontier_reward_training_snapshot_manifest_plan_endpoint_rejects_invalid_input`、route mount 和 documentation baseline 覆盖。

### 12.72b 第三轮已实现：low-cardinality health operations profile（迭代 70b）

承接 OpenTelemetry / Prometheus 对 metric / label cardinality 的约束，本轮把 `/health` 的后台维护状态补成可给 monitoring / alerting 使用的低基数运营摘要，而不是要求监控系统解析 raw runtime snapshot。

- 新增 `docs/external-project-research/opentelemetry-prometheus/README.md`，记录 OpenTelemetry semantic conventions 和 Prometheus label discipline 对 WebArchiver 十亿级 URL / 千亿级 attempt 健康面的启发。
- `GET /health` 继续保留完整 `background_maintenance` snapshot 给人工 drill-down，同时新增 `operations_profile.profile=opentelemetry-prometheus-inspired-api-health-operations-profile-v1`。
- `operations_profile` 聚合 `task_status_counts`、`current_error_task_count`、`error_type_counts`、`advisory_lock_enabled_task_count`、`advisory_lock_skipped_total` 和 `advisory_lock_last_acquired_counts`，并保留低基数 `service_status` 与 `background_maintenance_enabled`。
- limitations 固定包含 `compact_health_profile_only`、`low_cardinality_fields_only`、`not_raw_error_text`、`not_raw_advisory_lock_keys`、`not_worker_identity` 和 `not_raw_urls`，避免把 raw error text、advisory lock key、worker id、stack trace 或 URL 扩散到健康检查和未来 metrics labels。
- 该 profile 不是 Prometheus endpoint，也不是 OpenTelemetry exporter；它只是当前 API health contract，后续 exporter 应从 compact profile 映射，而不是从详细 snapshot 生成高基数维度。
- 测试：`test_health_includes_low_cardinality_operations_profile_without_raw_runtime_values`。

### 12.72c 第三轮已实现：topic scorer deployment profile（迭代 70c）

承接 Vespa model/version deployment 和 MLflow Model Registry 的 registered model / model version / aliases / tags 思路，本轮把 topic scorer 的当前部署状态做成只读 registry-style profile。

- 新增 `docs/external-project-research/mlflow-model-registry/README.md`，记录 registered model、model version、aliases、tags 和 deployment workflow 对 WebArchiver scorer 控制面的启发。
- 新增 `TopicLearningService.scorer_deployment_profile()` 和 `GET /api/topic-review/scorer-deployment-profile`，profile 为 `mlflow-vespa-inspired-topic-scorer-deployment-profile-v1`。
- profile 从最近 `topic_scorer_versions` 汇总 `active_scorer_version`、status counts、deployment status counts 和 bounded `deployment_profiles`；每个 scorer version 只暴露 scorer version id/version、status、deployment status、base version、example count、feature-log coverage status、activation reason、validation holdout status 和 activation time。
- deployment status 是部署 readiness metadata：active row 标记 `active`，false-positive regression / parameter drift 过大的版本标记 `blocked`，candidate 版本标记 `needs_manual_review`。
- limitations 明确 `compact_deployment_profile_only`、`bounded_scorer_versions_only`、`not_model_artifact_registry`、`not_online_ab_test`、`not_automatic_scorer_activation`、`raw_training_examples_not_returned` 和 `raw_urls_not_returned`，因此该 endpoint 不返回 raw training examples、raw URL、feature rows 或 model artifact，也不自动激活 scorer。
- 测试：`test_scorer_deployment_profile_summarizes_recent_versions_without_raw_training_data` 和 `test_topic_review_scorer_deployment_profile_endpoint_returns_profile`。

### 12.72d 第三轮已实现：generated crawler deployment profile（迭代 70d）

承接 Dagster asset checks、schedules 和 sensors 的分层边界，本轮把 generated crawler 的 registry state 与最近质量检查证据合并为只读部署复审 profile。

- 新增 `docs/external-project-research/dagster/README.md`，记录 software-defined assets、asset checks、schedules、sensors、run key 和 cursor 对 generated crawler 复审/定时运行边界的启发。
- 新增 `GeneratedScriptRunService.generated_crawler_deployment_profile()` 和 `GET /api/generated-scripts/deployment-profile`，profile 为 `dagster-inspired-generated-crawler-deployment-profile-v1`。
- profile 查询 bounded `crawler_scripts` registry rows，并复用最近 `generated_script_runs` 的 promotion readiness evidence，输出 active script count、registry status counts、promotion status counts、deployment status counts 和 bounded `script_profiles`。
- 每个 script profile 只返回 script id、registry status、`is_active`、latest run id、promotion status、deployment status、accepted run count、failed expectation count、saved-information hit rate、low-noise readable rate 和 blockers，不返回 script path、raw script source、raw URL、raw field value 或 raw validation payload。
- limitations 明确 `compact_deployment_profile_only`、`recent_runs_only`、`bounded_scripts_only`、`not_dagster_asset_graph`、`not_schedule_runtime`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`，因此该 endpoint 是 deployment review surface，不是 Dagster asset graph、schedule/sensor runtime、run-key cursor store 或自动 promotion executor。
- 测试：`test_generated_crawler_deployment_profile_combines_registry_and_promotion_readiness_without_raw_payloads` 和 `test_generated_crawler_deployment_profile_route_uses_bounded_limit`。

### 12.72e 第三轮已实现：generated crawler automation plan documentation（迭代 70e）

承接 Dagster schedules、sensors、RunRequest run key 和 cursor 的自动化边界，本轮补齐只读 generated crawler automation plan 文档契约。

- `GET /api/generated-scripts/automation-plan?limit=20` 从 `GET /api/generated-scripts/deployment-profile` 的 bounded deployment view 派生 `generated_crawler_automation_plan.profile=dagster-inspired-generated-crawler-automation-plan-v1`，不读取 raw crawler script source 或 raw validation payloads。
- default `limit=20`，route 使用 `limit + 1` probe；`schedule_candidates`、`sensor_candidates` 和 `repair_candidates` 都暴露 `candidate_limit`、`candidate_count`、`candidate_total_count` 和 `candidate_truncated`。
- `schedule_candidates` 只包含 active scripts，`sensor_candidates` 只包含 `ready_for_review` trial scripts，`repair_candidates` 只包含 `needs_repair` scripts；Disabled/insufficient scripts are skipped except via counts/statuses。
- 响应包含 `run_key_policy`、`cursor_plan`、`automation_status_counts` 和 bounded input metadata `deployment_profile`，用于说明未来 schedule/sensor 去重和 cursor progress 形状。
- limitations 明确 `compact_automation_plan_only`、`derived_from_deployment_profile`、`not_schedule_runtime`、`not_sensor_daemon`、`not_persistent_cursor_store`、`not_run_launcher`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是只读 advisory plan，不是 schedule runtime、sensor daemon、persistent cursor store、run launcher 或自动 promotion executor。
- 文档 baseline：`test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads` 和 `test_generated_crawler_automation_plan_route_uses_bounded_limit`。

### 12.72f 第三轮已实现：generated crawler automation request ledger（迭代 70f）

承接 Temporal schedule / workflow identity、Schedule ID、ScheduleOverlapPolicy 和 workflow id reuse / conflict policy 的边界，本轮把上一轮 automation plan 的 run key 落成 durable request ledger，但仍不执行 crawler。

- 新增 `generated_crawler_automation_requests`，字段只保存 `run_key`、script/run id、automation kind/status、deployment status、trigger、request status、requested time 和 compact `request_json`。
- 表级唯一约束 `uq_generated_crawler_automation_requests_run_key` 把重复 automation run key 收敛成 already-recorded metadata；`ix_generated_crawler_automation_requests_kind_status` 和 `ix_generated_crawler_automation_requests_status_requested` 支持后续 worker 按 kind/status/time 扫描 pending requests。
- 新增 `GeneratedScriptRunService.record_generated_crawler_automation_requests()` 和 `POST /api/generated-scripts/automation-requests?limit=20`，响应 `temporal-inspired-generated-crawler-automation-request-ledger-v1`。
- 响应包含 `request_status_counts`、`inserted_request_count`、`already_recorded_request_count`、input candidate bounded metadata 和 bounded request summaries；重复 run key 不会创建第二个 runnable request。
- limitations 明确 `request_ledger_only`、`derived_from_automation_plan`、`not_workflow_runtime`、`not_schedule_daemon`、`not_crawler_execution`、`not_persistent_cursor_store`、`not_atomic_database_upsert`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 POST 是 future generated crawler worker 的 idempotency boundary，不是 Temporal workflow runtime、schedule daemon、persistent cursor store、crawler execution runtime 或自动 promotion executor。
- 测试：`test_generated_crawler_automation_request_table_columns_and_indexes`、`test_generated_crawler_automation_request_migration_metadata`、`test_record_generated_crawler_automation_requests_dedupes_by_run_key_without_launching_runs`、`test_generated_crawler_automation_requests_route_records_bounded_plan` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.72g 第三轮已实现：generated crawler automation request ledger read-only listing（迭代 70g）

承接上一轮 Temporal-inspired request ledger，本轮先增加 operator visibility，而不进入 worker claim / lease / crawler execution。

- 新增 `GeneratedScriptRunService.list_generated_crawler_automation_requests()` 和 `GET /api/generated-scripts/automation-requests?limit=20&status=pending`，响应 `temporal-inspired-generated-crawler-automation-request-list-v1`。
- 该 GET 按可选 `status` 和可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter` 先过滤 request status / worker queue kind，再按 `requested_at` / `id` 对 `generated_crawler_automation_requests` 做 `limit + 1` bounded preview，返回 `request_truncated`、bounded `request_status_counts`、bounded `automation_kind_counts` 和 compact request summaries。
- 返回的 counts 只统计当前 bounded response，不伪装成全表聚合。
- response 不返回 `request_json`、raw URL、脚本源码或 raw validation payload。
- limitations 明确 `read_only_ledger_view`、`bounded_preview`、`not_request_claim`、`not_worker_lease`、`not_workflow_runtime`、`not_schedule_daemon`、`not_crawler_execution`、`not_persistent_cursor_store`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 GET 是 generated crawler automation request ledger 的只读观察面和 kind-routed queue preview，不会 claim request、创建 worker lease、执行 crawler、推进 schedule cursor 或自动 promotion。
- 测试：`test_list_generated_crawler_automation_requests_filters_pending_with_bounded_preview`、`test_list_generated_crawler_automation_requests_filters_by_automation_kind`、`test_generated_crawler_automation_requests_route_lists_bounded_status_filter`、`test_generated_crawler_automation_requests_route_lists_automation_kind_filter`、`test_generated_crawler_automation_requests_route_rejects_invalid_automation_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.72h 第三轮已实现：generated crawler automation request claim lease（迭代 70h）

承接 request ledger 和 read-only listing，本轮对照 SQS visibility timeout、BullMQ stalled job lock 和 Temporal activity heartbeat timeout，增加 generated crawler automation request 的最小 claim lease，但仍不执行 crawler。

- 新增迁移 `0042_add_generated_crawler_automation_request_claim_lease`，为 `generated_crawler_automation_requests` 增加 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`claim_count` 和 `claim_json`。
- 新增索引 `ix_generated_crawler_automation_requests_status_claim_expires` 和 `ix_generated_crawler_automation_requests_worker_status_expires`，用于后续按 request status / claim expiry / worker 扫描 claimed rows。
- 新增 `GeneratedScriptRunService.claim_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/{request_id}/claim`，响应 `temporal-sqs-inspired-generated-crawler-automation-request-claim-v1`。
- 该 service 对 request row 使用 row lock；只有 `request_status=pending` 的 request 会变成 `claimed`，非 pending row 返回 `claim_status=not_claimable` 且不改动。
- claim response 返回一次性 `claim_token`；DB 只保存 SHA-256 `claim_token_hash` 和 16 字符 `claim_token_hash_prefix`，compact response 不返回 `request_json`、raw URL 或脚本源码。
- limitations 明确 `claim_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是 future generated crawler worker 的一次性 visibility claim，不是 crawler executor、schedule daemon、heartbeat loop、renewal endpoint、completion protocol、stale-claim reclaimer、cursor advancement 或自动 promotion。
- 测试：`test_claim_generated_crawler_automation_request_marks_pending_with_visibility_token_without_execution`、`test_claim_generated_crawler_automation_request_rejects_non_pending_without_mutation`、`test_generated_crawler_automation_request_claim_route_delegates_with_worker_and_visibility_timeout`、`test_generated_crawler_automation_request_claim_route_rejects_invalid_payload_before_service`、`test_generated_crawler_automation_request_claim_lease_migration_metadata` 和 `test_alembic_revision_graph_loads_generated_crawler_automation_requests_head`。

### 12.73h 第三轮已实现：generated crawler automation request completion protocol（迭代 71h）

承接 claim lease，本轮对照 SQS DeleteMessage receipt handle、BullMQ lock token 和 Temporal asynchronous activity completion task token，增加 generated crawler automation request 的 token-checked completion boundary，但仍不执行 crawler。

- 新增迁移 `0043_add_generated_crawler_automation_request_completion`，为 `generated_crawler_automation_requests` 增加 `completed_at`、`completion_status` 和 `completion_json`。
- 新增索引 `ix_generated_crawler_automation_requests_status_completed`，用于后续按 terminal status / completed time 做 bounded review。
- 新增 `GeneratedScriptRunService.complete_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/{request_id}/complete`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-v1`。
- 该 service 对 request row 使用 row lock；只有 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 request 会变成 `completed` 或 `failed`。
- completion evidence 写入 compact `completion_json`，只保存 low-cardinality summary / reason，不返回 raw `claim_token`、`request_json`、raw URL 或脚本源码；completion response 只回显 `claim_token_hash_prefix`。
- limitations 明确 `completion_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat`、`not_claim_renewal`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是 future generated crawler worker 的 ack/fail boundary，不是 crawler executor、schedule daemon、heartbeat loop、renewal endpoint、stale-claim reclaimer、cursor advancement 或自动 promotion。
- 测试：`test_complete_generated_crawler_automation_request_closes_claim_with_token_without_execution`、`test_complete_generated_crawler_automation_request_rejects_bad_token_without_mutation`、`test_generated_crawler_automation_request_completion_route_delegates_with_token_and_status`、`test_generated_crawler_automation_request_completion_route_rejects_invalid_payload_before_service`、`test_generated_crawler_automation_request_completion_migration_metadata` 和 `test_alembic_revision_graph_loads_generated_crawler_automation_requests_head`。

### 12.73i 第三轮已实现：generated crawler automation request claim renewal（迭代 71i）

承接 claim + completion，本轮对照 SQS `ChangeMessageVisibility`、BullMQ lock renewal / stalled job 和 Temporal activity heartbeat timeout，增加 generated crawler automation request 的显式 claim renewal，但仍不执行 crawler。

- 新增 `GeneratedScriptRunService.renew_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/{request_id}/renew`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-v1`。
- 该 service 对 request row 使用 row lock；只有 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 request 会更新 `claim_expires_at`。
- renewal evidence 写入 compact `claim_json`，profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-renewal-metadata-v1`，包含 `renewed_at`、`visibility_timeout_seconds`、previous claim metadata、`claim_token_hash_prefix` 和 `launch_crawler=false`；不返回 raw `claim_token`、`request_json`、raw URL 或脚本源码。
- response 返回 `renewal_result`、`renewed_at`、新 `claim_expires_at`、`visibility_timeout_seconds` 和 compact request summary。
- limitations 明确 `renewal_only`、`claim_token_required`、`claim_token_hash_only_verified`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_background_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是 explicit visibility extension，不是 crawler executor、background heartbeat loop、worker daemon、completion protocol、dead-letter policy、cursor advancement 或自动 promotion。
- 测试：`test_renew_generated_crawler_automation_request_extends_claim_with_token_without_execution`、`test_renew_generated_crawler_automation_request_rejects_expired_claim_without_mutation`、`test_generated_crawler_automation_request_renewal_route_delegates_with_token_and_timeout`、`test_generated_crawler_automation_request_renewal_route_rejects_invalid_payload_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74h 第三轮已实现：generated crawler automation request stale reclaim（迭代 72h）

承接 claim + completion，本轮对照 SQS visibility timeout expiry / dead-letter `maxReceiveCount` 和 BullMQ stalled / `maxStalledCount`，增加 generated crawler automation request 的 bounded stale claim reclaim + max-stalled policy，但仍不执行 crawler。

- 新增 `GeneratedScriptRunService.reclaim_stale_generated_crawler_automation_requests()` 和 `POST /api/generated-scripts/automation-requests/reclaim-stale`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-v1`。
- 该 service 使用 `ix_generated_crawler_automation_requests_status_claim_expires` 对 `request_status=claimed` 且 `claim_expires_at` 已过期的 rows 做 bounded row-lock scan。
- `claim_count < max_stalled_count` 的 expired claim 会从 `request_status=claimed` 改回 `request_status=pending`，并清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash` 和 `claim_token_hash_prefix`。
- `claim_count >= max_stalled_count` 的 expired claim 会变成 `request_status=failed` / `completion_status=failed`，并写入 compact dead-letter `completion_json` evidence；不创建独立 dead-letter queue。
- `claim_json` 写入 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-stale-reclaim-metadata-v1`，只保存 compact previous claim metadata、`max_stalled_count`、`reclaim_action` 和 `launch_crawler=false`，不返回 `request_json`、raw URL 或脚本源码。
- response 返回 `reclaim_limit`、`max_stalled_count`、`reclaimed_request_count`、`dead_lettered_request_count`、`expired_claim_count`、`reclaim_truncated` 和 compact request summaries。
- limitations 明确 `bounded_reclaim`、`stale_claim_reclaim_only`、`max_stalled_policy`、`not_background_reclaim_scheduler`、`not_claim_renewal`、`not_worker_heartbeat`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是 manual visibility timeout reclaim + in-ledger max-stalled failure policy，不是 crawler executor、background reclaim scheduler、claim renewal、heartbeat loop、独立 dead-letter queue、cursor advancement 或自动 promotion。
- 测试：`test_reclaim_stale_generated_crawler_automation_requests_requeues_expired_claims_without_execution`、`test_reclaim_stale_generated_crawler_automation_requests_dead_letters_over_max_stalled_without_execution`、`test_reclaim_stale_generated_crawler_automation_requests_skips_unexpired_and_terminal_rows`、`test_generated_crawler_automation_request_stale_reclaim_route_delegates_bounded_limit`、`test_generated_crawler_automation_request_stale_reclaim_route_delegates_max_stalled_count`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74i 第三轮已实现：generated crawler automation request health profile（迭代 72i）

承接 claim / renewal / completion / stale reclaim / max-stalled policy，本轮对照 SQS queue pressure 和 BullMQ stalled job observability，增加 generated crawler automation request 的 read-only health profile，但仍不执行 crawler 或 mutate request。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_health_profile()` 和 `GET /api/generated-scripts/automation-requests/health-profile?limit=20&max_stalled_count=3`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-health-profile-v1`。
- 该 service 支持可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`，先过滤对应 worker queue kind，再按 `requested_at` / `id` 做 bounded recent sample，返回 `request_status_counts`、`automation_kind_counts`、`claim_pressure`、`heartbeat_pressure`、`stale_claim_count`、`renewable_claim_count`、`heartbeat_reported_claim_count`、`heartbeat_missing_claim_count`、`latest_heartbeat_age_seconds`、`worker_stage_counts`、`max_stalled_risk_count` 和 `dead_lettered_request_count`。
- stale / dead-letter previews 只返回 compact request summaries，不返回 `request_json`、raw URL、脚本源码或 full claim token hash。
- limitations 明确 `read_only_health_profile`、`bounded_recent_sample`、`not_full_ledger_scan`、`not_reclaim_operation`、`not_request_claim`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_worker_liveness_probe`、`not_background_reclaim_scheduler`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 该 endpoint 是 operator pressure / heartbeat coverage / kind-routed queue pressure view，不是 claim / renew / reclaim / complete mutation、background stalled checker、worker heartbeat loop、worker liveness probe、schedule daemon 或 crawler executor。
- 测试：`test_generated_crawler_automation_request_health_profile_summarizes_claim_pressure_without_raw_payloads`、`test_generated_crawler_automation_request_health_profile_filters_by_automation_kind`、`test_generated_crawler_automation_request_health_profile_route_delegates_bounded_limit_and_max_stalled`、`test_generated_crawler_automation_request_health_profile_route_delegates_automation_kind_filter`、`test_generated_crawler_automation_request_health_profile_route_rejects_invalid_automation_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74i.1 第三轮已实现：generated crawler automation request queue profile（迭代 72i.1）

承接 kind-routed listing / health profile / claim-next preview，本轮对照 Temporal task queue、SQS queue age 和 BullMQ waiting set operator 视角，增加 generated crawler automation request 的 pending queue pressure profile，但仍不 claim、创建 token 或执行 crawler。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_queue_profile()` 和 `GET /api/generated-scripts/automation-requests/queue-profile?limit=20`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-queue-profile-v1`。
- service 只按 `request_status=pending`、可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`、`requested_at` / `id` 读取 bounded pending sample，返回 `pending_kind_counts`、`oldest_pending_age_seconds`、`pending_age_buckets` 和 `kind_profiles`。
- `pending_age_buckets` 固定包含 `lt_5m`、`5m_to_1h`、`1h_to_6h` 和 `gte_6h`；每个 kind profile 只保留 pending count、oldest pending time / age、同一组 age buckets 和 next request id，不返回 `request_json`、raw URL 或脚本源码。
- limitations 明确 `read_only_queue_profile`、`bounded_pending_sample`、`not_full_ledger_scan`、`not_request_claim`、`not_worker_lease`、`not_claim_token_creation`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_generated_crawler_automation_request_queue_profile_summarizes_pending_pressure_by_kind`、`test_generated_crawler_automation_request_queue_profile_filters_by_automation_kind`、`test_generated_crawler_automation_request_queue_profile_route_delegates_limit_and_kind`、`test_generated_crawler_automation_request_queue_profile_route_rejects_invalid_automation_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74j 第三轮已实现：generated crawler automation request dead-letter review（迭代 72j）

承接 stale reclaim 的 max-stalled failed policy 和 health profile 的 dead-letter pressure 视图，本轮对照 SQS dead-letter/redrive、BullMQ failed set / `maxStalledCount` 和 Temporal asynchronous activity completion failure boundary，增加 generated crawler automation request 的只读 failed/dead-letter review surface，但仍不 retry、redrive 或执行 crawler。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_dead_letter_review()` 和 `GET /api/generated-scripts/automation-requests/dead-letter-review?limit=20`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-review-v1`。
- 该 service 只读取 `request_status=failed` 的 bounded recent sample，返回 `review_cards`、`failure_reason_counts`、`completion_profile_counts`、`automation_kind_counts`、`dead_lettered_request_count` 和 `review_truncated`。
- review card 只返回 compact request metadata、completion profile、failure reason / error type、claim count、`max_stalled_count` 和 `review_action`，不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。
- limitations 明确 `read_only_dead_letter_review`、`bounded_recent_sample`、`not_full_ledger_scan`、`not_reclaim_operation`、`not_retry_operation`、`not_request_claim`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 该 endpoint 是 operator review view，不是 SQS redrive task、BullMQ retry operation、Temporal activity retry/heartbeat loop、claim/reclaim mutation、schedule daemon 或 crawler executor。
- 测试：`test_generated_crawler_automation_request_dead_letter_review_summarizes_failed_requests_without_raw_payloads`、`test_generated_crawler_automation_request_dead_letter_review_route_delegates_bounded_limit`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74j.1 第三轮已实现：generated crawler automation request completion outcome profile（迭代 72j.1）

承接 completion primitive、queue profile 和 dead-letter review，本轮对照 Temporal async completion、SQS terminal message outcome 和 BullMQ completed/failed sets，增加 generated crawler automation request 的只读 terminal outcome profile，用于 future generated-crawler improvement review，但仍不 retry、requeue、claim、执行 crawler 或自动 promotion。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_completion_outcome_profile()` 和 `GET /api/generated-scripts/automation-requests/completion-outcome-profile?limit=20`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-completion-outcome-profile-v1`。
- service 只按 `request_status in (completed, failed)`、可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`、`completed_at` / `id` 读取 bounded terminal sample，返回 `completion_status_counts`、`automation_kind_counts`、`failure_reason_counts`、`dead_lettered_request_count` 和 `kind_outcome_profiles`。
- 每个 kind outcome profile 只保留 terminal request count、completed/failed counts、failure reason counts 和 dead-lettered count；不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。
- limitations 明确 `read_only_completion_outcome_profile`、`bounded_terminal_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 测试：`test_generated_crawler_automation_request_completion_outcome_profile_summarizes_terminal_outcomes`、`test_generated_crawler_automation_request_completion_outcome_profile_filters_by_automation_kind`、`test_generated_crawler_automation_request_completion_outcome_profile_route_delegates_limit_and_kind`、`test_generated_crawler_automation_request_completion_outcome_profile_route_rejects_invalid_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74j.2 第三轮已实现：generated crawler automation request improvement priority profile（迭代 72j.2）

承接 terminal outcome profile，本轮对照 Temporal task queue outcome observability、SQS failed message review 和 BullMQ failed set operator workflow，增加 generated crawler automation request 的只读 failed-outcome improvement priority profile，把失败原因转成低基数修复/学习动作优先级，但仍不 retry、requeue、claim、执行 crawler 或自动 promotion。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_improvement_priority_profile()` 和 `GET /api/generated-scripts/automation-requests/improvement-priority-profile?limit=20`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-improvement-priority-profile-v1`。
- service 只按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`、`completed_at` / `id` 读取 bounded failed sample，返回 `failure_reason_counts`、`automation_kind_counts`、`repair_action_counts` 和 bounded `improvement_priority_profiles`。
- repair action 只包含低基数分类：`manual_review_before_requeue`、`prioritize_generated_spec_or_schema_repair`、`inspect_worker_runtime` 和 `inspect_failed_request_summary`；每个 profile 只保留 action、priority rank、failed request count、kind/reason counts、dead-letter count 和 bounded `sample_request_ids`。
- limitations 明确 `read_only_improvement_priority_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 测试：`test_generated_crawler_automation_request_improvement_priority_profile_summarizes_failed_actions`、`test_generated_crawler_automation_request_improvement_priority_profile_filters_by_automation_kind`、`test_generated_crawler_automation_request_improvement_priority_profile_route_delegates_limit_and_kind`、`test_generated_crawler_automation_request_improvement_priority_profile_route_rejects_invalid_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74j.3 第三轮已实现：generated crawler automation request repair advisory preview（迭代 72j.3）

承接 improvement priority profile，本轮增加 generated crawler automation request 的只读 failed-request repair advisory queue preview，把失败行转成 compact advisory repair item，给 operator 或后续 AI repair loop 查看候选顺序，但仍不创建 repair job、retry、requeue、claim、执行 crawler 或自动 promotion。

- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_repair_advisory_preview()` 和 `GET /api/generated-scripts/automation-requests/repair-advisory-preview?limit=20`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-repair-advisory-preview-v1`。
- service 只按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`、可选 `repair_action=manual_review_before_requeue|prioritize_generated_spec_or_schema_repair|inspect_worker_runtime|inspect_failed_request_summary` / `repair_action_filter`、可选 compact `failure_reason` / `failure_reason_filter`、`completed_at` / `id` 读取 bounded failed sample，返回 `repair_action_counts` 和 bounded `advisory_repair_items`。
- 每个 advisory item 是 compact request card，只保留 request/run/script ids、automation/deployment metadata、completion profile、failure reason、低基数 `repair_action`、`advisory_priority_rank` 和 `dead_lettered`，不返回 `request_json`、raw URL、raw worker identity、脚本源码、claim token hash 或 hash prefix。
- limitations 明确 `read_only_repair_advisory_preview`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 测试：`test_generated_crawler_automation_request_repair_advisory_preview_returns_bounded_action_items`、`test_generated_crawler_automation_request_repair_advisory_preview_filters_by_automation_kind`、`test_generated_crawler_automation_request_repair_advisory_preview_filters_by_repair_action`、`test_generated_crawler_automation_request_repair_advisory_preview_filters_by_failure_reason`、`test_generated_crawler_automation_request_repair_advisory_preview_route_delegates_limit_and_kind`、`test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_invalid_kind_before_service`、`test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_invalid_repair_action_before_service`、`test_generated_crawler_automation_request_repair_advisory_preview_route_rejects_raw_failure_reason_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74k 第三轮已实现：generated crawler automation request manual requeue（迭代 72k）

承接 failed/dead-letter review，本轮对照 SQS DLQ redrive、BullMQ failed job retry 和 Temporal retry/settlement 边界，增加 generated crawler automation request 的手动 requeue primitive，但仍不自动 retry、claim 或执行 crawler。

- 新增 `GeneratedScriptRunService.requeue_failed_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/{request_id}/requeue`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-v1`。
- 请求体必须包含 reviewer；service 对目标 row 使用 row lock，只允许 `request_status=failed` 的 request 重置为 `pending`。
- requeue 会清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`completed_at`、`completion_status` 和 `completion_json`，并 `reset_claim_count=true`，让后续 worker claim 从 fresh redrive count 开始。
- 持久 `claim_json` 写入 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-requeue-metadata-v1`、compact previous completion metadata、`requeue_action=failed_to_pending` 和 `launch_crawler=false`；不复制 `request_json`、raw URL、raw worker identity、脚本源码或 claim token hash。
- limitations 明确 `manual_requeue_only`、`failed_request_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_request_claim`、`not_worker_heartbeat_loop`、`not_background_redrive_task`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 该 endpoint 是 operator-triggered failed-to-pending reset，不是 SQS bulk redrive task、BullMQ `retryJobs` worker loop、Temporal activity retry policy、schedule daemon、cursor advancement 或 crawler executor。
- 测试：`test_requeue_failed_generated_crawler_automation_request_resets_terminal_state_without_execution`、`test_requeue_failed_generated_crawler_automation_request_route_delegates_with_reviewer`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74l 第三轮已实现：generated crawler automation request claim-next polling（迭代 72l）

承接 explicit claim lease，本轮对照 SQS ReceiveMessage、BullMQ getNextJob 和 Temporal worker task queue polling，增加 generated crawler automation request 的 claim-next primitive，但仍不执行 crawler。

- 新增 `GeneratedScriptRunService.claim_next_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/claim-next`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-v1`。
- service 按 `request_status=pending`、可选 `automation_kind_filter`、`requested_at`、`id` 做 `bounded_pending_scan`，使用 row lock / skip locked claim 下一条 pending request。
- `automation_kind=schedule|sensor|repair` 提供 queue_style_kind_routing，让 schedule worker、review sensor worker 和 repair worker 可以只领取自己支持的 request kind。
- claim-next 复用 explicit claim 的 visibility timeout、一次性 `claim_token`、SHA-256 `claim_token_hash` / prefix、`claimed_by_worker`、`claimed_at`、`claim_expires_at` 和 compact request summary 语义。
- no-pending 路径返回 `claim_next_result=no_pending_request`，不 commit、不执行 crawler、不推进 cursor。
- limitations 明确 `claim_next_only`、`bounded_pending_scan`、`queue_style_kind_routing`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_claim_next_generated_crawler_automation_request_claims_oldest_pending_without_execution`、`test_claim_next_generated_crawler_automation_request_returns_no_pending_without_commit`、`test_claim_next_generated_crawler_automation_request_filters_pending_by_automation_kind`、`test_generated_crawler_automation_request_claim_next_route_delegates_with_worker_and_visibility_timeout` 和 `test_generated_crawler_automation_request_claim_next_route_rejects_blank_worker_before_service`。

### 12.74l.1 第三轮已实现：generated crawler automation request claim-next preview（迭代 72l.1）

承接 claim-next polling，本轮增加同一 pending order 的只读 preview，让 operator 或 worker rollout 在真正 claim 前确认 kind-routed queue order，但仍不创建 worker ownership、claim token 或执行 crawler。

- 新增 `GeneratedScriptRunService.preview_next_generated_crawler_automation_request()` 和 `GET /api/generated-scripts/automation-requests/claim-next-preview`，响应 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-claim-next-preview-v1`。
- service 按 `request_status=pending`、可选 `automation_kind=schedule|sensor|repair` / `automation_kind_filter`、`requested_at`、`id` 做 `bounded_pending_scan`，返回下一条 compact pending request summary。
- preview 不使用 row lock、不写 `claimed_by_worker`、不创建 `claim_token`、不 commit、不执行 crawler、不推进 cursor。
- limitations 明确 `read_only_claim_next_preview`、`bounded_pending_scan`、`not_request_claim`、`not_worker_lease`、`not_claim_token_creation`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_worker_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_preview_next_generated_crawler_automation_request_returns_oldest_pending_without_mutation`、`test_preview_next_generated_crawler_automation_request_returns_no_pending_without_commit`、`test_generated_crawler_automation_request_claim_next_preview_route_delegates_automation_kind_filter`、`test_generated_crawler_automation_request_claim_next_preview_route_rejects_invalid_automation_kind_before_service`、`test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard` 和 `test_generated_crawler_automation_request_ledger_records_run_key_dedupe_without_execution`。

### 12.74m 第三轮已实现：generated crawler automation request heartbeat checkpoint（迭代 72m）

承接 claim-next polling，本轮对照 Temporal activity heartbeat、Prefect worker state 和 Celery task progress update，增加 generated crawler automation request 的 token-checked heartbeat primitive，但仍不执行 crawler。

- 新增 `GeneratedScriptRunService.heartbeat_generated_crawler_automation_request()` 和 `POST /api/generated-scripts/automation-requests/{request_id}/heartbeat`，响应 `temporal-prefect-celery-inspired-generated-crawler-automation-request-heartbeat-v1`。
- 请求必须提供 matching `worker_id`、matching `claim_token` 和 `worker_stage`；stage 只允许 `claimed`、`fetching`、`executing`、`saving` 或 `completing`。
- service 对 request row 使用 row lock；只有 `request_status=claimed`、`claimed_by_worker` 匹配、`claim_expires_at` 未过期且 `claim_token` SHA-256 hash 匹配 `claim_token_hash` 的 request 会写入 heartbeat evidence。
- heartbeat evidence 写入 compact `claim_json`，包含 `worker_stage`、`heartbeat_at`、previous claim metadata、hash prefix、compact progress summary 和 `launch_crawler=false`；不返回 `request_json`、raw URL、raw token 或脚本源码。
- limitations 明确 `heartbeat_only`、`claim_token_required`、`claim_token_hash_only_verified`、`compact_progress_only`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_background_heartbeat_loop`、`not_claim_renewal`、`not_completion_protocol`、`not_auto_script_promotion`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_heartbeat_generated_crawler_automation_request_records_progress_without_execution`、`test_heartbeat_generated_crawler_automation_request_rejects_bad_token_without_mutation`、`test_generated_crawler_automation_request_heartbeat_route_delegates_with_token_stage_and_progress` 和 `test_generated_crawler_automation_request_heartbeat_route_rejects_blank_stage_before_service`。

### 12.74n 第三轮已实现：generated crawler quality-improvement profile（迭代 72n）

承接 generated crawler 运行证据，本轮对照 whylogs / Evidently compact monitoring，增加只读质量趋势 profile，让 operator 能看到同一 script 从 first run 到 latest run 的 saved-information、readability、validation 和 repair-pressure 变化，但仍不训练模型或触发修复。

- 新增 `GeneratedScriptRunService.quality_improvement_profile()` 和 `GET /api/generated-scripts/quality-improvement-profile`，响应 `whylogs-evidently-inspired-generated-quality-improvement-profile-v1`。
- service 读取 bounded recent-run summaries，按 script 聚合 first/latest run，输出 `quality_score_delta`、`saved_information_hit_rate_delta`、`low_noise_readable_rate_delta`、failed quality metric / schema field / near-duplicate pressure delta、latest acceptance status、`improvement_status` 和 `improvement_status_counts`。
- quality score 只由 compact counts 派生：saved-information hit rate、low-noise readable rate、validation quality gate 和 repair pressure penalty；不读取 raw URL、raw saved value、raw text、validation payload、script source 或 worker identity。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_script_profiles`、`not_time_series_store`、`not_model_training_signal`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_text_not_returned`。
- 测试：`test_quality_improvement_profile_tracks_per_script_trend_without_raw_payloads`、`test_quality_improvement_profile_route_uses_bounded_limit`、`test_generated_scripts_route_exists` 和 generated scorecard truncation parametrization。

### 12.74o 第三轮已实现：topic feature-log capacity plan（迭代 72o）

承接 Vespa feature logging、River online learning 和 topic scorer maintenance，本轮补充 topic scorer 训练证据的容量诊断，让十亿级 frontier URL 下 retained scorer versions 的 compact feature rows 有明确 sizing 和非目标边界。

- 新增 `TopicLearningService.topic_feature_log_capacity_plan()` 和 `GET /api/topic-review/feature-log-capacity-plan`，响应 `vespa-river-inspired-topic-feature-log-capacity-plan-v1`。
- plan 按 `expected_frontier_url_count`、`labeled_sample_rate`、`average_feature_log_bytes`、`retained_scorer_version_count` 和 `shard_count` 估算 `estimated_labeled_example_count`、`estimated_feature_row_count`、总 GiB 和 per-shard row/byte sizing。
- row shape 只保留 URL id、scorer/version key、低基数 scoring features、label bucket 和 `raw_url_persisted=false`；training boundaries 明确 snapshot 来自 bounded feature rows + labels，holdout 是 deterministic URL-id bucket，online update 仍需 manual learning run 或 review gate。
- limitations 明确 `capacity_plan_only`、`not_runtime_feature_store`、`not_online_training_job`、`not_model_artifact_registry`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_feature_log_capacity_plan_sizes_compact_training_evidence_without_raw_urls`、`test_topic_feature_log_capacity_plan_rejects_invalid_inputs`、`test_topic_review_feature_log_capacity_plan_endpoint_returns_plan` 和 `test_topic_review_feature_log_capacity_plan_endpoint_rejects_invalid_inputs`。

### 12.74o.1 第三轮已实现：frontier LTR feature-store readiness profile（迭代 72o.1）

承接 topic feature-log capacity plan，本轮对照 Apache Solr Learning To Rank 的 feature store / model store / feature logging 边界，补充一个只读 LTR readiness profile，用于判断当前 frontier topic feature logs 和人工 judgment 是否已经足以进入后续 offline LTR-style training。

- 新增 `docs/external-project-research/apache-solr-ltr/README.md`，记录 Solr LTR 的 feature store、model store、feature logging transformer、sparse/dense feature output 和 rerank boundary 对 WebArchiver frontier ranking 的启发。
- 新增 `TopicLearningService.frontier_ltr_feature_store_profile()` 和 `GET /api/topic-review/frontier-ltr-feature-store-profile`，响应 `solr-ltr-inspired-frontier-feature-store-profile-v1`。
- profile 从 bounded recent `TopicFrontierState.metadata_json.topic_feature_log` 和 `TopicPageLabelRecord` 汇总 feature store name、feature schema version、sparse compact JSON format、model store activation boundary、feature log coverage、judgment count、label counts、topic / uncertainty score buckets、feature name counts、`raw_like_feature_name_count`、graph feature coverage 和 training readiness。
- raw-like feature names 只计数不作为可消费 feature 输出；limitations 明确 `bounded_recent_state_sample_only`、`bounded_recent_judgment_sample_only`、`not_runtime_feature_store`、`not_ltr_model_training`、`not_runtime_frontier_rerank`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_frontier_ltr_feature_store_profile_summarizes_feature_logs_without_raw_urls`、`test_frontier_ltr_feature_store_profile_rejects_invalid_limit`、`test_topic_review_frontier_ltr_feature_store_profile_endpoint_returns_profile` 和 `test_topic_review_frontier_ltr_feature_store_profile_endpoint_rejects_invalid_limit`。

### 12.74p 第三轮已实现：topic active-learning sample plan（迭代 72p）

承接 River / Vowpal Wabbit active learning 思路，本轮补充 topic review 的主动学习采样容量诊断，让十亿级 frontier URL 下 uncertain / novelty candidates 的人工复审 queue sizing 有明确 metadata-only 边界。

- 新增 `TopicLearningService.topic_active_learning_sample_plan()` 和 `GET /api/topic-review/active-learning-sample-plan`，响应 `river-vowpal-inspired-topic-active-learning-sample-plan-v1`。
- plan 按 `expected_frontier_url_count`、`uncertain_candidate_rate`、`novelty_candidate_rate`、`target_review_sample_rate`、`average_candidate_row_bytes` 和 `shard_count` 估算 candidate count、target review sample count、candidate/sample bytes 和 per-shard sizing。
- candidate row shape 只保留 `url_id`、`topic_bucket`、`scorer_version`、`sample_reason`、topic/uncertainty/novelty/priority score 和低基数 routing fields；sampling policy 使用 `deterministic_url_id_bucket_plus_score_priority`，dedupe key 为 `url_id_plus_scorer_version_plus_sample_reason`，label sink 仍是 `topic_page_labels`。
- limitations 明确 `capacity_plan_only`、`not_runtime_sampler`、`not_review_queue_table`、`not_labeling_job`、`not_online_training_job`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_active_learning_sample_plan_sizes_uncertainty_and_novelty_review_queue`、`test_topic_active_learning_sample_plan_rejects_invalid_inputs`、`test_topic_review_active_learning_sample_plan_endpoint_returns_plan` 和 `test_topic_review_active_learning_sample_plan_endpoint_rejects_invalid_inputs`。

### 12.74p.0 第三轮已实现：topic scorer feature-cache lookup plan（迭代 72p.0）

承接 topic feature-log training evidence 与 search-scale frontier scoring，本轮对照 Vespa online ranking 和 RocksDB-style bounded key-value lookup，增加只读 topic scorer feature-cache lookup 容量诊断，让十亿级 URL 在线打分前的 compact feature reads、hit/miss pressure 和 per-shard sizing 有明确边界。

- 新增 `TopicLearningService.topic_scorer_feature_cache_plan()` 和 `GET /api/topic-review/scorer-feature-cache-plan`，响应 `vespa-rocksdb-inspired-topic-scorer-feature-cache-plan-v1`。
- plan 按 `expected_frontier_url_count`、`scored_url_fraction_per_day`、`average_feature_cache_row_bytes`、`cache_hit_rate`、`retained_scorer_version_count` 和 `shard_count` 估算 `estimated_scored_url_count_per_day`、`estimated_feature_cache_row_count`、总 GiB、`estimated_cache_hit_count_per_day`、`estimated_cache_miss_count_per_day` 和 per-shard row/byte sizing。
- `feature_cache_row_shape` 只保留 URL id、scorer/schema version、digest、apex domain、path/context buckets、graph feature digest 和 refresh bucket，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`；`lookup_boundaries.online_lookup=bounded_feature_cache_read_before_topic_scoring`，miss policy 是从 frontier evidence 重算 compact features，activation gate 仍是 manual scorer review。
- limitations 明确 `capacity_plan_only`、`not_runtime_feature_store`、`not_online_training_job`、`not_model_registry`、`not_automatic_scorer_activation`、`not_frontier_claim`、`not_crawler_execution`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_scorer_feature_cache_plan_sizes_online_lookup_pressure_without_raw_urls`、`test_topic_scorer_feature_cache_plan_rejects_invalid_inputs`、`test_topic_review_scorer_feature_cache_plan_endpoint_returns_plan` 和 `test_topic_review_scorer_feature_cache_plan_endpoint_rejects_invalid_inputs`。

### 12.74p.0.pg 第三轮已实现：pgvector semantic embedding capacity plan（迭代 72p.0.pg）

承接 pgvector 研究中“先决定 embedding model、维度、注入层、索引类型”的要求，本轮增加只读 semantic topic embedding 容量诊断，用于在安装 pgvector、引入 embedding runtime 或建 HNSW index 前估算十亿级 search documents 下的 vector storage / index pressure。

- 新增 `TopicLearningService.topic_embedding_capacity_plan()` 和 `GET /api/topic-review/topic-embedding-capacity-plan`，响应 `pgvector-inspired-topic-embedding-capacity-plan-v1`。
- plan 按 `expected_document_count`、`embedding_dimension`、`bytes_per_dimension`、`retained_embedding_versions`、`indexed_document_fraction`、`hnsw_index_overhead_ratio` 和 `shard_count` 估算 `estimated_indexed_document_count`、`estimated_retained_vector_count`、vector storage GiB、HNSW index GiB、总 GiB 和 per-shard sizing。
- `embedding_model_contract` 固定 candidate family 为 small local sentence embedding model，candidate dimensions 为 384 / 768，`distance_metric=cosine`，`vector_type=halfvec`，并要求 `embedding_model_version_required=true`。
- `injection_layer_plan.primary_layer=capture_search_documents`，secondary layer 为 `topic_centroids`，`urls_table_embedding=not_primary_storage_layer`；row shape 只保留 `capture_search_document_id`、embedding model/schema version、`embedding_halfvec`、content digest prefix、language bucket、topic centroid version 和 day bucket，`raw_url_persisted=false`、`raw_page_text_persisted=false`。
- limitations 明确 `capacity_plan_only`、`not_pgvector_extension_install`、`not_embedding_model_runtime`、`not_embedding_table_migration`、`not_hnsw_index_creation`、`not_runtime_vector_search`、`not_semantic_deduplication_decision`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_embedding_capacity_plan_sizes_pgvector_storage_without_raw_text`、`test_topic_embedding_capacity_plan_rejects_invalid_inputs`、`test_topic_review_topic_embedding_capacity_plan_endpoint_returns_plan` 和 `test_topic_review_topic_embedding_capacity_plan_endpoint_rejects_invalid_inputs`。

### 12.74p.0.1 第三轮已实现：topic scorer refresh backlog plan（迭代 72p.0.1）

承接 scorer feature-cache lookup plan，本轮对照 Vespa scorer deployment 与 River-style bounded drift response，增加只读 topic scorer refresh backlog 容量诊断，让 scorer 或 feature schema 变更后十亿级 frontier URL 的 stale score refresh pressure 有明确 sizing 和非目标边界。

- 新增 `TopicLearningService.topic_scorer_refresh_backlog_plan()` 和 `GET /api/topic-review/scorer-refresh-backlog-plan`，响应 `vespa-river-inspired-topic-scorer-refresh-backlog-plan-v1`。
- plan 按 `expected_frontier_url_count`、`stale_score_fraction`、`refresh_capacity_per_day`、`target_refresh_days`、`average_refresh_marker_bytes` 和 `shard_count` 估算 `estimated_stale_score_row_count`、`target_refresh_capacity_count`、`estimated_refresh_days_required`、`estimated_backlog_over_target_count`、`refresh_pressure` 和 per-shard stale marker sizing。
- `refresh_marker_shape` 只保留 refresh generation、URL id、scorer/schema version、priority bucket、stale reason、last scored day bucket 和 retry count bucket，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`；`refresh_boundaries.work_source=frontier_score_metadata_without_raw_url_scan`，未来 worker claim boundary 必须是 `future_refresh_worker_must_use_frontier_lease_or_queue_claim`。
- limitations 明确 `capacity_plan_only`、`not_runtime_refresh_queue`、`not_refresh_worker`、`not_frontier_claim`、`not_crawler_execution`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_scorer_refresh_backlog_plan_bounds_stale_scoring_work`、`test_topic_scorer_refresh_backlog_plan_rejects_invalid_inputs`、`test_topic_review_scorer_refresh_backlog_plan_endpoint_returns_plan` 和 `test_topic_review_scorer_refresh_backlog_plan_endpoint_rejects_invalid_inputs`。

### 12.74p.0.cc 第三轮已实现：sitemap refresh capacity plan（迭代 72p.0.cc）

承接 Crawler-Commons sitemap parser / sitemap index 研究中“把 sitemap discovery 从单次解析推进到可恢复 fetch / refresh / recursive index 调度”的建议，本轮先增加只读 sitemap refresh 容量诊断，避免在还没有 sitemap fetcher、递归 runtime 或 URL-seen store 前直接创建新队列。

- 新增 `scheduler.sitemaps.sitemap_refresh_capacity_plan()` 和 `GET /api/frontier/sitemap-refresh-capacity-plan`，响应 `crawler-commons-inspired-sitemap-refresh-capacity-plan-v1`。
- plan 按 `expected_site_count`、`average_root_sitemap_refs_per_site`、`average_child_sitemaps_per_index`、`average_url_entries_per_sitemap`、`refresh_interval_seconds`、`average_sitemap_fetch_bytes`、`average_refresh_row_bytes`、`shard_count` 和 `max_index_depth` 估算 `estimated_root_sitemap_ref_count`、`estimated_child_sitemap_ref_count`、`estimated_total_sitemap_fetch_count`、`estimated_candidate_url_count_per_refresh`、fetch GiB、compact refresh row GiB 和 per-shard sizing。
- `refresh_row_shape` 只保留 sitemap URL hash、refresh bucket、sitemap depth、sitemap kind、lastmod / ETag / content digest prefix、candidate URL count bucket、warning count bucket 和 parent sitemap hash prefix；声明 `raw_sitemap_url_persisted=false`、`raw_candidate_urls_persisted=false`、`payload_bytes_persisted=false`。
- `scheduler_contract` 明确 root source 是 robots `Sitemap:` refs 和 operator seeded refs，index policy 是 bounded same-site recursive sitemap index refresh，URL entries 只在 topic/scope review 后进入 frontier ingest，recrawl signal 是 lastmod 或 content digest change。
- limitations 明确 `capacity_plan_only`、`not_sitemap_fetcher`、`not_recursive_sitemap_runtime`、`not_network_request`、`not_frontier_enqueue`、`not_url_seen_store`、`not_topic_scoring_runtime`、`not_host_budget_mutation`、`raw_sitemap_urls_not_returned`、`raw_candidate_urls_not_returned` 和 `payload_bytes_not_read`。
- 测试：`test_sitemap_refresh_capacity_plan_sizes_recursive_index_refresh_without_raw_urls`、`test_sitemap_refresh_capacity_plan_rejects_invalid_inputs`、`test_sitemap_refresh_capacity_plan_route_returns_compact_capacity_diagnostic` 和 `test_sitemap_refresh_capacity_plan_route_rejects_invalid_request`。

### 12.74p.1 第三轮已实现：topic active-learning retention plan（迭代 72p.1）

承接 active-learning sample plan，本轮对照 River streaming sample budget 与 Label Studio bounded task export，增加主动学习候选 retention 容量诊断，避免十亿级 frontier URL 下 review candidates 演化成无界热队列。

- 新增 `TopicLearningService.topic_active_learning_retention_plan()` 和 `GET /api/topic-review/active-learning-retention-plan`，响应 `river-label-studio-inspired-topic-active-learning-retention-plan-v1`。
- plan 按 `expected_candidate_count_per_day`、`hot_retention_days`、`cold_retention_days`、`average_candidate_row_bytes`、`review_completion_rate` 和 `shard_count` 估算 hot review rows、reviewed/expired rows、hot/cold bytes 和 per-shard hot row sizing。
- `retention_boundaries` 明确 hot window 只保存 reviewable candidates，cold window 只保存 compact label evidence / sampling statistics，过期策略为 `candidate_day_bucket_ttl_after_hot_retention`，dedupe key 为 `url_id_plus_scorer_version_plus_sample_reason_plus_candidate_day`，label sink 仍是 `topic_page_labels`。
- limitations 明确 `capacity_plan_only`、`not_runtime_review_queue`、`not_labeling_job`、`not_candidate_delete_job`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_active_learning_retention_plan_bounds_hot_review_candidates`、`test_topic_active_learning_retention_plan_rejects_invalid_inputs`、`test_topic_review_active_learning_retention_plan_endpoint_returns_plan` 和 `test_topic_review_active_learning_retention_plan_endpoint_rejects_invalid_inputs`。

### 12.74p.2 第三轮已实现：topic active-learning aging pressure plan（迭代 72p.2）

承接 active-learning retention plan，本轮对照 River streaming backpressure 与 Label Studio 人工 review throughput，增加主动学习候选 aging pressure 容量诊断，避免 candidate inflow 在十亿级 frontier URL 下持续高于 review capacity 后变成无界待审 backlog。

- 新增 `TopicLearningService.topic_active_learning_aging_pressure_plan()` 和 `GET /api/topic-review/active-learning-aging-pressure-plan`，响应 `river-label-studio-inspired-topic-active-learning-aging-pressure-plan-v1`。
- plan 按 `expected_candidate_count_per_day`、`review_capacity_per_day`、`hot_retention_days`、`target_backlog_days`、`average_candidate_row_bytes` 和 `shard_count` 估算 hot candidate inflow、review capacity、`estimated_unreviewed_aging_count`、`target_hot_backlog_count`、`estimated_backlog_over_target_count`、per-shard aging sizing、`pressure_status` 和 `recommended_candidate_acceptance_rate`。
- `control_boundaries` 明确 inflow gate 是 `deterministic_candidate_acceptance_rate_before_label_task_creation`，aging metric 是 `unreviewed_candidates_reaching_hot_retention_boundary`，target backlog 是 `review_capacity_per_day_times_target_backlog_days`，dedupe key 和 label sink 仍复用 active-learning candidate / `topic_page_labels` 边界。
- limitations 明确 `capacity_plan_only`、`not_runtime_sampler`、`not_runtime_review_queue`、`not_labeling_job`、`not_candidate_delete_job`、`not_online_training_job`、`not_automatic_scorer_activation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_topic_active_learning_aging_pressure_plan_bounds_unreviewed_backlog`、`test_topic_active_learning_aging_pressure_plan_rejects_invalid_inputs`、`test_topic_review_active_learning_aging_pressure_plan_endpoint_returns_plan` 和 `test_topic_review_active_learning_aging_pressure_plan_endpoint_rejects_invalid_inputs`。

### 12.74q 第三轮已实现：generated crawler learning backlog profile（迭代 72q）

承接 generated crawler 质量趋势和 repair evidence，本轮对照 Evidently compact monitoring 与 Guardrails failure feedback，增加只读 learning backlog profile，让 operator 能按 compact 质量/runtime/保存信息证据排序后续模型、Generated Spec 和 save-policy 改进方向，但仍不训练模型、创建 repair job 或执行 crawler。

- 新增 `GeneratedScriptRunService.learning_backlog_profile()` 和 `GET /api/generated-scripts/learning-backlog-profile`，响应 `evidently-guardrails-inspired-generated-learning-backlog-profile-v1`。
- service 读取 bounded recent-run summaries，只保留每个 script 的 latest run，输出 `learning_priority_counts`、`learning_signal_counts`、bounded `backlog_items`、`learning_backlog_item_limit`、`learning_backlog_item_count`、`learning_backlog_item_total_count` 和 `learning_backlog_item_truncated`。
- backlog item 将 validation failures、template noise、schema failures、runtime failures、saved-information gap、low-noise gap、near-duplicate storage pressure、selector drift 或 accepted baseline 转成低基数 signals，并给出 `recommended_focus`，例如 `tighten_save_policy_template_noise`、`repair_schema_extraction`、`stabilize_runtime_execution`、`improve_saved_information_capture`、`tighten_near_duplicate_storage_skip_policy`、`repair_selector_artifact` 或 `monitor_quality_regression`。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_backlog_items`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_generated_crawler_learning_backlog_profile_prioritizes_compact_improvement_signals`、`test_generated_crawler_learning_backlog_profile_bounds_items` 和 `test_generated_crawler_learning_backlog_profile_route_uses_bounded_limit`。

### 12.74r 第三轮已实现：topic frontier shard capacity plan（迭代 72r）

承接 ready-queue-first frontier、worker lease 和 topic active-learning 容量诊断，本轮对照 UbiCrawler host partition、Rendezvous hashing worker assignment 以及 Cassandra/RocksDB compact ready-row layout，增加只读 topic frontier shard capacity plan，用于估算十亿级 URL 下 ready queue shard / worker sizing 是否足够，但仍不创建第二套 queue、不扫描 live queue、不 claim 或执行 crawler。

- 新增 `TopicLearningService.frontier_shard_capacity_plan()` 和 `GET /api/topic-review/frontier-shard-capacity-plan`，响应 `ubicrawler-rendezvous-cassandra-inspired-frontier-shard-capacity-plan-v1`。
- plan 按 `expected_frontier_url_count`、`ready_queue_fraction`、`average_ready_row_bytes`、`shard_count`、`worker_count` 和 `target_rows_per_worker` 估算 `estimated_ready_queue_row_count`、总 GiB、per-shard row/byte sizing、estimated shards/rows per worker 和 `worker_pressure`。
- `ready_row_shape` 只保留 shard/priority/time bucket/url id key、`url_digest64`、`apex_domain_id`、topic score bucket、crawl status 和 lease generation，并声明 `raw_url_persisted=false`、`raw_page_text_persisted=false`。
- limitations 明确 `capacity_plan_only`、`not_runtime_queue_scan`、`not_worker_rebalance_operation`、`not_frontier_claim`、`not_crawler_execution`、`not_queue_table_creation`、`raw_urls_not_returned` 和 `raw_page_text_not_returned`。
- 测试：`test_frontier_shard_capacity_plan_sizes_hot_queue_without_raw_urls`、`test_frontier_shard_capacity_plan_rejects_invalid_inputs`、`test_topic_review_frontier_shard_capacity_plan_endpoint_returns_plan` 和 `test_topic_review_frontier_shard_capacity_plan_endpoint_rejects_invalid_inputs`。

### 12.74s 第三轮已实现：WACZ fixity inventory capacity plan（迭代 72s）

承接多 capture WACZ manifest plan、BagIt payload/tag manifest 边界和 S3 Inventory-style 离线审计，本轮增加只读 WACZ fixity inventory capacity plan，让 operator 能在真正 builder 读取 payload 前估算 `manifest-sha256.txt`、`tagmanifest-sha256.txt`、archive part 和 manifest inventory 的规模。

- 新增 `artifact_storage_wacz_fixity_inventory_plan()` 和 `GET /api/captures/artifact-storage-wacz-fixity-inventory-plan`，响应 `bagit-wacz-inspired-fixity-inventory-plan-v1`。
- plan 按 `expected_capture_count`、`captures_per_archive_part`、`average_archive_part_payload_bytes`、`average_manifest_path_bytes` 和 `shard_count` 估算 archive part count、archive payload TiB、payload/tag manifest rows and bytes，以及 per-shard manifest rows。
- `component_inventory` 只列 `archive/part-*.warc.gz`、`indexes/index.cdxj`、`pages/pages.jsonl`、`datapackage.json` 和 `datapackage-digest.json`，并声明 `payload_bytes_read=false`、`artifact_paths_returned=false`。
- limitations 明确 `capacity_plan_only`、`metadata_only`、`payload_bytes_not_read`、`not_multi_capture_wacz_builder`、`not_fixity_verification_runtime`、`not_storage_inventory_reader`、`not_zip64_validation`、`artifact_paths_not_returned` 和 `raw_urls_not_returned`。
- 测试：`test_artifact_storage_wacz_fixity_inventory_plan_sizes_bagit_manifests_without_payload_reads`、`test_artifact_storage_wacz_fixity_inventory_plan_rejects_invalid_inputs` 和 `test_artifact_storage_wacz_fixity_inventory_plan_route_returns_capacity_plan`。

### 12.74t 第三轮已实现：generated crawler learning export capacity plan（迭代 72t）

承接 generated crawler learning backlog profile，本轮对照 Label Studio compact labeling export、MLflow model registry 边界和 Delta-style offline snapshot，增加只读 learning export capacity plan，用于估算未来模型/spec/save-policy 改进所需的 compact learning evidence snapshot 容量，但仍不导出 raw payload、不训练模型、不创建 repair job、不执行 crawler。

- 新增 `GeneratedScriptRunService.learning_export_capacity_plan()` 和 `GET /api/generated-scripts/learning-export-capacity-plan`，响应 `label-studio-mlflow-delta-inspired-generated-learning-export-capacity-plan-v1`。
- plan 按 `expected_run_count`、`average_compact_row_bytes`、`learning_backlog_candidate_rate`、`validation_holdout_fraction`、`retained_export_window_count` 和 `shard_count` 估算 learning candidate rows、training/validation rows、retained export rows、总 GiB 和 per-shard rows/bytes。
- `compact_row_shape` 只保留 script/run id、export window、evidence schema version、acceptance status、learning priority/signals、recommended focus、quality counters、saved-information rates、runtime failure buckets、selector drift buckets 和人工 review / promotion / repair outcome labels。
- limitations 明确 `capacity_plan_only`、`not_runtime_export_job`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_learning_export_capacity_plan_sizes_compact_training_evidence`、`test_generated_crawler_learning_export_capacity_plan_rejects_invalid_inputs` 和 `test_generated_crawler_learning_export_capacity_plan_route_delegates_inputs`。

### 12.74ta 第三轮已实现：generated crawler learning export readiness profile（迭代 72ta）

承接 generated crawler learning backlog profile 与 learning export capacity plan，本轮对照 Label Studio bounded task export、MLflow registry-style readiness metadata 和 Delta-style partition contract，增加只读 learning export readiness profile，用于判断最近 generated runs 哪些已具备进入未来 compact learning snapshot 的 row evidence，但仍不写 snapshot、不导出 raw payload、不训练模型、不创建 repair job、不执行 crawler。

- 新增 `GeneratedScriptRunService.learning_export_readiness_profile()` 和 `GET /api/generated-scripts/learning-export-readiness-profile`，响应 `label-studio-mlflow-delta-inspired-generated-learning-export-readiness-profile-v1`。
- profile 从 recent `generated_script_runs.compact_learning_summaries` 读取 acceptance、validation、runtime、saved-information 和 selector compact summaries，输出 `export_ready_run_count`、`export_readiness_counts`、`learning_priority_counts`、`learning_signal_counts`、`evidence_coverage` 和 bounded `export_row_profiles`。
- 每个 `export_row_profiles` item 只保留 script/run id、acceptance status、`export_readiness_status`、learning priority/score/signals、recommended focus、quality counters、saved-information rates 和 label requirement flags；`export_partition_contract.evidence_schema_version=generated-learning-export-row-v1`，partition key 为 `script_id_hash_plus_run_id_bucket`。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_export_row_profiles`、`not_runtime_export_job`、`not_snapshot_writer`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`not_raw_validation_store`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_learning_export_readiness_profile_shapes_compact_rows_without_raw_payloads`、`test_generated_crawler_learning_export_readiness_profile_bounds_rows` 和 `test_generated_crawler_learning_export_readiness_profile_route_uses_bounded_limit`。

### 12.74tb 第三轮已实现：generated crawler learning sample manifest profile（迭代 72tb）

承接 learning export readiness profile，本轮对照 Label Studio compact labeling manifests、MLflow dataset/run lineage 和 Delta-style deterministic train/holdout split，增加只读 learning sample manifest profile，用于审计未来训练/holdout 样本清单，但仍不写训练样本表、不建立 holdout dataset store、不写 snapshot、不导出 raw payload、不训练模型。

- 新增 `GeneratedScriptRunService.learning_sample_manifest_profile()` 和 `GET /api/generated-scripts/learning-sample-manifest-profile`，响应 `label-studio-mlflow-delta-inspired-generated-learning-sample-manifest-profile-v1`。
- profile 复用 recent learning export row profile，输出 bounded `manifest_entries`、`split_counts`、`export_readiness_counts`、`learning_priority_counts` 和 `label_requirement_counts`。
- 每个 manifest entry 只保留 `sample_key_hash_prefix`、script/run id、`evidence_schema_version=generated-learning-export-row-v1`、deterministic train/holdout split、learning signal count、recommended focus count、quality counters、saved-information rates 和 label requirement flags。
- `sample_manifest_contract.split_policy=deterministic_sha256_mod_5_holdout`，只返回 sample key hash prefix，不返回 raw URL、raw text、raw field value、raw script source、raw prompt 或 raw completion。
- limitations 明确 `read_only_manifest_profile`、`recent_runs_only`、`bounded_manifest_entries`、`compact_learning_evidence_only`、`not_runtime_export_job`、`not_snapshot_writer`、`not_training_sample_table`、`not_holdout_dataset_store`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_learning_sample_manifest_profile_builds_deterministic_compact_entries` 和 `test_generated_crawler_learning_sample_manifest_profile_route_uses_bounded_limit`。

### 12.74tb2 第三轮已实现：generated crawler compact learning sample label ledger（迭代 72tb2）

承接 learning sample manifest profile，本轮增加最小 compact label ledger，用于把人工 review、usefulness、topic relevance、failure reason 等低基数标签写成可审计事实，但仍不保存 raw sample、DOM、URL、字段值、prompt、completion 或 reviewer 原文身份。

- 迁移 0081 新增 `generated_learning_sample_labels`，唯一键为 `label_key`，索引覆盖 sample hash、label kind/value、split/status recent review。
- 新增 `GeneratedScriptRunService.record_learning_sample_label()` / `POST /api/generated-scripts/learning-sample-label-record`，响应 `label-studio-mlflow-delta-inspired-generated-learning-sample-label-record-v1`。
- 新增 `GeneratedScriptRunService.learning_sample_label_profile()` / `GET /api/generated-scripts/learning-sample-label-profile`，响应 `label-studio-mlflow-delta-inspired-generated-learning-sample-label-profile-v1`。
- 新增 `GeneratedScriptRunService.learning_holdout_label_readiness_profile()` / `GET /api/generated-scripts/learning-holdout-label-readiness-profile`，响应 `label-studio-mlflow-inspired-generated-learning-holdout-label-readiness-profile-v1`。
- 新增 `GeneratedScriptRunService.learning_label_studio_task_export_profile()` / `GET /api/generated-scripts/learning-label-studio-task-export-profile`，响应 `label-studio-inspired-generated-learning-task-export-profile-v1`，输出 `label-studio-inspired-generated-learning-task-export-entry-v1` 脱敏 task handoff。
- 新增 `GeneratedScriptRunService.learning_holdout_dataset_package_profile()` / `GET /api/generated-scripts/learning-holdout-dataset-package-profile`，响应 `mlflow-delta-inspired-generated-learning-holdout-dataset-package-profile-v1`，输出 `mlflow-delta-inspired-generated-learning-holdout-dataset-row-v1` compact package preview。
- label row 只保存 `sample_key_hash_prefix`、script/run id、`evidence_schema_version`、split、低基数 `label_kind` / `label_value` / `label_status`、confidence bucket、source、`reviewer_hash_prefix` 和 compact `label_json`。
- holdout readiness profile 只按 deterministic holdout manifest 和 label ledger 的 `sample_key_hash_prefix` 计算 label coverage、missing count 和 bounded missing entries，不物化 raw sample。
- task export profile 只返回 sample/task hash、split、learning priority、label requirements 和已有 label kind/value summary；不返回 raw sample，也不调用 Label Studio API。
- limitations 明确 `compact_learning_sample_label_ledger_write`、`bounded_learning_sample_label_sample`、`bounded_label_studio_task_export_profile`、`compact_holdout_dataset_package_profile`、`not_label_studio_api_sync`、`not_training_sample_table`、`not_raw_sample_warehouse`、`not_label_studio_task_exporter`、`not_holdout_dataset_store`、`not_offline_replay_executor`、`not_training_job`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_prompts_not_returned`、`raw_completions_not_returned` 和 `reviewer_identity_not_returned`。
- 测试：`test_record_learning_sample_label_writes_compact_label_without_raw_values`、`test_learning_sample_label_profile_summarizes_compact_labels`、`test_learning_holdout_label_readiness_profile_joins_manifest_hashes_without_raw_samples`、`test_learning_label_studio_task_export_profile_builds_compact_tasks_without_raw_samples`、`test_learning_holdout_dataset_package_profile_builds_compact_rows_without_raw_samples`、`test_generated_crawler_learning_sample_label_record_route_delegates_sanitized_payload`、`test_generated_crawler_learning_sample_label_profile_route_delegates_filters`、`test_generated_crawler_learning_holdout_label_readiness_profile_route_delegates_inputs`、`test_generated_crawler_learning_label_studio_task_export_profile_route_delegates_filters` 和 `test_generated_crawler_learning_holdout_dataset_package_profile_route_delegates_inputs`。

### 12.74tc 第三轮已实现：generated prompt/model rollout decision ledger（迭代 72tc）

承接 prompt/model evaluation scorecard 和 rollback advisory preview，本轮对照 MLflow model registry 的审计边界与 Evidently experiment review workflow，增加最小 prompt/model rollout decision ledger，用于记录人工或控制器给出的 promote / hold / rollback / reject / shadow / experiment 决策，但仍不修改 prompt 配置、不切换模型、不执行自动回滚、不训练模型。

- 新增迁移 0077 和 ORM 表 `generated_prompt_model_rollout_decisions`，只保存 `decision_key`、prompt key/version/schema、model、可选 provider、decision/status、可选 target prompt version、compact evidence source/window、benchmark pass rate、acceptance/repair counters、decision reason/source 和 `decided_by_hash_prefix`。
- 新增 `GeneratedScriptRunService.record_prompt_model_rollout_decision()`、`POST /api/generated-scripts/prompt-model-rollout-decision-record`、`GeneratedScriptRunService.prompt_model_rollout_decision_profile()` 和 `GET /api/generated-scripts/prompt-model-rollout-decision-profile`。
- record 响应 profile 是 `mlflow-evidently-inspired-generated-prompt-model-rollout-decision-record-v1`，profile 响应是 `mlflow-evidently-inspired-generated-prompt-model-rollout-decision-profile-v1`；两者都不返回 raw prompt、raw completion、raw URL、HTML、request input、操作者原文身份或 API key。
- limitations 明确 `compact_decision_metadata_only`、`not_prompt_config_writer`、`not_model_registry`、`not_offline_replay_executor`、`not_auto_rollback` 和 `not_training_job`。
- 测试：`test_record_prompt_model_rollout_decision_writes_compact_idempotent_row_without_raw_payloads`、`test_prompt_model_rollout_decision_profile_returns_bounded_decision_counts`、`test_prompt_model_rollout_decision_record_route_delegates_compact_payload` 和 `test_prompt_model_rollout_decision_profile_route_uses_bounded_limit_and_filters`。

### 12.74td 第三轮已实现：generated prompt/model offline replay work-item handoff（迭代 72td）

承接 prompt/model rollback advisory preview、rollout decision ledger 和 learning sample manifest profile，本轮对照 MLflow evaluation jobs 与 offline replay queue 边界，增加最小 prompt/model offline replay work-item handoff。关键边界是：当前只入队 replay 候选，不执行 replay、不读取 payload、不运行 generated script、不修改 prompt 配置、不写 model registry。

- 新增迁移 0078 和 ORM 表 `generated_prompt_model_offline_replay_work_items`，只保存 `work_item_key`、prompt key/version/schema、model、可选 provider、replay kind/status、priority score、target prompt version、evidence source、trigger reason count、holdout sample count、candidate run count 和 compact JSON。
- 新增 `GeneratedScriptRunService.enqueue_prompt_model_offline_replay_work_items()`、`POST /api/generated-scripts/prompt-model-offline-replay-work-items-enqueue`、`GeneratedScriptRunService.prompt_model_offline_replay_work_item_profile()` 和 `GET /api/generated-scripts/prompt-model-offline-replay-work-item-profile`。
- enqueue 响应 profile 是 `mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-enqueue-v1`，profile 响应是 `mlflow-evidently-inspired-generated-prompt-model-offline-replay-work-item-profile-v1`；两者都不返回 raw prompt、raw completion、raw URL、HTML、request input 或 API key。
- limitations 明确 `offline_replay_work_item_enqueue_only`、`compact_advisory_evidence_only`、`not_offline_replay_executor`、`not_prompt_config_writer`、`not_model_registry`、`not_auto_rollback` 和 `not_training_job`。
- 测试：`test_enqueue_prompt_model_offline_replay_work_items_from_rollback_advisory_without_raw_payloads`、`test_prompt_model_offline_replay_work_item_profile_returns_bounded_pending_items`、`test_prompt_model_offline_replay_work_items_enqueue_route_uses_bounded_limit` 和 `test_prompt_model_offline_replay_work_item_profile_route_uses_bounded_limit_and_filters`。

### 12.74td.1 第三轮已实现：generated prompt/model offline replay execution plan gate（迭代 72td.1）

承接 compact holdout dataset package preview，本轮给 prompt/model offline replay 增加只读 execution plan gate。目标是让 operator 在 claim/process 前看到 pending replay work item 是否有足够的 labeled holdout package 支撑，而不是直接执行真实 replay、读取 raw sample 或运行 generated script。

- 新增 `GeneratedScriptRunService.prompt_model_offline_replay_execution_plan_profile()` / `GET /api/generated-scripts/prompt-model-offline-replay-execution-plan-profile`。
- 响应 profile 为 `mlflow-delta-inspired-generated-prompt-model-offline-replay-execution-plan-profile-v1`，输出 ready/blocked work item count、`execution_readiness_counts`、`blocker_counts` 和 `holdout_package_summary`。
- 每个 plan item 只返回 work item hash prefix、prompt/model/version/schema、replay kind/status、requested/available holdout sample count、candidate run count 和低基数 blockers；不返回 raw prompt、completion、URL、HTML、request input 或 claim token。
- limitations 明确 `read_only_offline_replay_execution_plan`、`compact_holdout_dataset_package_gate`、`bounded_offline_replay_work_item_sample`、`not_offline_replay_executor`、`not_generated_script_execution`、`not_payload_reader`、`not_prompt_config_writer`、`not_model_registry` 和 `not_training_job`。
- 测试：`test_prompt_model_offline_replay_execution_plan_profile_gates_on_holdout_package_without_raw_samples` 和 `test_prompt_model_offline_replay_execution_plan_profile_route_uses_holdout_gate_inputs`。

### 12.74u 第三轮已实现：generated crawler learning snapshot manifest plan（迭代 72u）

承接 generated crawler learning export capacity plan，本轮对照 Delta Lake Change Data Feed 的 versioned snapshot/change boundary 和 OpenLineage dataset facet 边界，增加只读 learning snapshot manifest plan，用于估算未来 compact learning export 的 manifest/checkpoint metadata，但仍不写 snapshot、不建 Delta table、不发送 lineage、不导出 raw payload、不训练模型、不创建 repair job、不执行 crawler。

- 新增 `GeneratedScriptRunService.learning_snapshot_manifest_plan()` 和 `GET /api/generated-scripts/learning-snapshot-manifest-plan`，响应 `delta-openlineage-inspired-generated-learning-snapshot-manifest-plan-v1`。
- plan 按 `expected_export_row_count`、`average_manifest_entry_bytes`、`export_window_count`、`shard_count` 和 `checkpoint_interval_windows` 估算 manifest entry count、manifest bytes、checkpoint count、per-window rows 和 per-shard/window rows。
- `manifest_entry_shape` 只保留 snapshot/window/shard key、evidence schema version、source watermark、producer version、input profile digest、row/byte/stat counters 和 digest fields；`snapshot_boundaries` 明确 manifest + compact JSONL/Parquet parts、monotonic snapshot id、OpenLineage-style dataset facets without payloads、Delta CDF-style append snapshot manifest only 和 manual review gate。
- limitations 明确 `capacity_plan_only`、`not_runtime_export_job`、`not_snapshot_writer`、`not_delta_table`、`not_lineage_server`、`not_training_job`、`not_model_registry`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_learning_snapshot_manifest_plan_shapes_checkpoint_metadata`、`test_generated_crawler_learning_snapshot_manifest_plan_rejects_invalid_inputs` 和 `test_generated_crawler_learning_snapshot_manifest_plan_route_delegates_inputs`。

### 12.74u.1 第三轮已实现：generated crawler learning snapshot manifest ledger（迭代 72u.1）

承接 generated crawler learning snapshot manifest plan，本轮把纯 metadata sizing 推进到 compact manifest ledger。目标是记录未来 compact learning export 的 snapshot/window/shard manifest facts，便于 operator 复盘水位、计数和 digest，而不是写 Parquet/JSONL、构建 Delta table、发送 OpenLineage、读取 raw sample 或启动 training。

- 新增迁移 0082 和 ORM 表 `generated_learning_snapshot_manifests`，只保存 `manifest_run_key`、snapshot/window/shard key、evidence schema version、producer version、`source_run_watermark`、`source_label_watermark`、`row_count`、`training_row_count`、`holdout_row_count`、`labeled_holdout_row_count`、`byte_count`、`manifest_digest_prefix`、content/input digest prefix、low-cardinality status 和 compact JSON。
- 新增 `GeneratedScriptRunService.record_learning_snapshot_manifest()` / `POST /api/generated-scripts/learning-snapshot-manifest-record`，响应 `delta-openlineage-inspired-generated-learning-snapshot-manifest-record-v1`。
- 新增 `GeneratedScriptRunService.learning_snapshot_manifest_profile()` / `GET /api/generated-scripts/learning-snapshot-manifest-profile`，响应 `delta-openlineage-inspired-generated-learning-snapshot-manifest-profile-v1`。
- ledger/profile 不保存或返回 raw URL、正文、字段值、脚本源码、prompt、completion、request input 或 API key；limitations 明确 `not_runtime_export_job`、`not_raw_sample_warehouse`、`not_delta_table`、`not_lineage_server`、`not_training_job` 和 `not_model_registry`。
- 测试：`test_record_learning_snapshot_manifest_writes_compact_manifest_without_raw_values`、`test_learning_snapshot_manifest_profile_summarizes_compact_manifest_ledger`、`test_generated_crawler_learning_snapshot_manifest_record_route_delegates_sanitized_payload`、`test_generated_crawler_learning_snapshot_manifest_profile_route_delegates_filters` 和 `test_generated_learning_snapshot_manifests_table_exposes_compact_columns`。

### 12.74u.2 第三轮已实现：generated crawler learning snapshot export work-item handoff（迭代 72u.2）

承接 generated crawler learning snapshot manifest ledger，本轮把 manifest facts 推进到 compact export work-item handoff queue。目标是给后续可恢复 snapshot writer 提供 pending work item 入口，而不是在当前步骤读取 raw sample、写 JSONL/Parquet、构建 Delta table、发送 lineage 或训练模型。

- 新增迁移 0083 和 ORM 表 `generated_learning_snapshot_export_work_items`，只保存 `work_item_key`、manifest id、snapshot/window/shard key、`export_kind`、`export_status`、priority score、evidence schema version、producer version、`manifest_run_key_hash_prefix`、`manifest_digest_prefix`、content digest prefix、`source_run_watermark`、`source_label_watermark`、row/training/holdout/labeled-holdout/byte counters 和 compact JSON。
- 新增 `GeneratedScriptRunService.enqueue_learning_snapshot_export_work_items()` / `POST /api/generated-scripts/learning-snapshot-export-work-items-enqueue`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-enqueue-v1`。
- 新增 `GeneratedScriptRunService.learning_snapshot_export_work_item_profile()` / `GET /api/generated-scripts/learning-snapshot-export-work-item-profile`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-profile-v1`。
- work-item enqueue/profile 不保存或返回 raw URL、正文、字段值、脚本源码、prompt、completion、request input 或 API key；limitations 明确 `not_snapshot_writer`、`not_delta_table`、`not_lineage_server`、`not_raw_sample_warehouse`、`not_training_job` 和 `not_model_registry`。
- 测试：`test_enqueue_learning_snapshot_export_work_items_from_manifest_ledger_without_raw_values`、`test_learning_snapshot_export_work_item_profile_summarizes_pending_queue`、`test_generated_crawler_learning_snapshot_export_work_items_enqueue_route_delegates_payload`、`test_generated_crawler_learning_snapshot_export_work_item_profile_route_delegates_filters` 和 `test_generated_learning_snapshot_export_work_items_table_exposes_compact_columns`。

### 12.74u.3 第三轮已实现：generated crawler learning snapshot export work-item lifecycle（迭代 72u.3）

承接 generated crawler learning snapshot export work-item handoff，本轮给队列补齐 token-checked claim lifecycle。目标是让后续 snapshot writer daemon 可以用一致的 claim/heartbeat/complete/reclaim 协议消费 work item，而不是在本轮读取 raw sample、写 JSONL/Parquet、构建 Delta table、发送 lineage 或训练模型。

- 新增迁移 0084，为 `generated_learning_snapshot_export_work_items` 增加 `worker_id`、`claim_token_hash`、`claim_token_hash_prefix`、`claimed_at`、`claim_expires_at`、`last_heartbeat_at`、`completed_at`、`attempt_count` 和 claim expiry index。
- 新增 `GeneratedScriptRunService.claim_next_learning_snapshot_export_work_item()` / `POST /api/generated-scripts/learning-snapshot-export-work-item-claim-next`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-claim-next-v1`，raw claim token 只返回一次，DB 只保存 hash。
- 新增 `GeneratedScriptRunService.heartbeat_learning_snapshot_export_work_item()` / `POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/heartbeat`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-heartbeat-v1`。
- 新增 `GeneratedScriptRunService.complete_learning_snapshot_export_work_item()` / `POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/complete`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-completion-v1`。
- 新增 `GeneratedScriptRunService.reclaim_expired_learning_snapshot_export_work_items()` / `POST /api/generated-scripts/learning-snapshot-export-work-item-reclaim-expired`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-work-item-expired-claim-reclaim-v1`。
- lifecycle 原语不保存或返回 raw URL、正文、字段值、脚本源码、prompt、completion、request input 或 API key；limitations 明确 `not_snapshot_writer`、`not_delta_table`、`not_lineage_server`、`not_raw_sample_warehouse`、`not_training_job` 和 `not_model_registry`。
- 测试：`test_learning_snapshot_export_work_item_claim_heartbeat_and_complete_are_token_checked`、`test_reclaim_expired_learning_snapshot_export_work_items_resets_or_fails_claims`、`test_generated_crawler_learning_snapshot_export_work_item_claim_next_route_delegates_payload`、`test_generated_crawler_learning_snapshot_export_work_item_reclaim_route_delegates_payload` 和 `test_generated_learning_snapshot_export_claims_migration_metadata`。

### 12.74u.4 第三轮已实现：generated crawler learning snapshot export result ledger（迭代 72u.4）

承接 generated crawler learning snapshot export work-item lifecycle，本轮增加 compact result ledger、compact artifact writer 和 process-claimed primitive。目标是给后续真实 Delta / JSONL / Parquet snapshot writer 提供可审计 artifact/result sink，而不是在当前步骤读取 raw sample、构建 Delta table、发送 lineage 或训练模型。

- 新增迁移 0085 和 ORM 表 `generated_learning_snapshot_export_results`，只保存 `result_key`、work item id/key hash、snapshot/window/shard key、export kind、result status、row/training/holdout/labeled-holdout/byte counters、evidence source、artifact/manifest digest prefix、worker hash prefix、claim token hash prefix 和 compact JSON。
- 新增迁移 0086，为 `generated_learning_snapshot_export_results` 增加私有 `artifact_storage_key`、`artifact_storage_key_hash_prefix`、`artifact_size_bytes` 和 `artifact_content_type`，让 compact artifact 后续可按 ledger 恢复读取；API / profile 只返回 `artifact_digest_prefix`、`artifact_storage_key_hash_prefix` 和 size bucket / byte count，不返回 raw storage key。
- 新增 `GeneratedScriptRunService.process_claimed_learning_snapshot_export_work_item()` / `POST /api/generated-scripts/learning-snapshot-export-work-items/{work_item_id}/process-claimed`，响应 `delta-openlineage-inspired-generated-learning-snapshot-export-work-item-process-claimed-v1`，只在 claim guard 通过后基于 existing work item metadata 写 `delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-v1` content-addressed compact JSON artifact，把 `delta-openlineage-inspired-generated-learning-snapshot-compact-artifact-write-v1` artifact write evidence 写入 `delta-openlineage-inspired-generated-learning-snapshot-export-result-record-v1` result ledger，可选 complete work item。
- 新增 `GeneratedScriptRunService.learning_snapshot_export_worker_tick()` / `POST /api/generated-scripts/learning-snapshot-export-worker-tick`，响应 `delta-openlineage-temporal-inspired-generated-learning-snapshot-export-worker-tick-v1`，单次同步 claim 一个 pending row 并在服务内部调用 process-claimed，响应不返回 raw claim token。
- 新增 `webarchiver generated-learning-snapshot-export-worker-daemon` / compose profile `generated-learning-snapshot-export-worker`，输出 `generated-learning-snapshot-export-worker-daemon-run-v1`，循环调用 worker tick 并汇总 claimed / processed / result ledger / completion / idle counts。
- 新增 `GeneratedScriptRunService.learning_snapshot_export_result_profile()` / `GET /api/generated-scripts/learning-snapshot-export-result-profile`，响应 `delta-openlineage-inspired-generated-learning-snapshot-export-result-profile-v1`。
- 新增 `GeneratedScriptRunService.learning_snapshot_export_artifact_fixity_profile()` / `GET /api/generated-scripts/learning-snapshot-export-artifact-fixity-profile`，响应 `delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-profile-v1`，bounded 读取 result ledger 私有 artifact pointer 指向的 compact JSON object，校验 digest prefix、size 和 compact artifact schema；row profile 为 `delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-row-v1`。
- 新增 `GeneratedScriptRunService.record_learning_snapshot_export_artifact_fixity()` / `POST /api/generated-scripts/learning-snapshot-export-artifact-fixity-records`，响应 `delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-batch-v1`，把 `delta-openlineage-inspired-generated-learning-snapshot-export-artifact-fixity-record-v1` 写回 result JSON。
- result ledger / processor / worker tick / daemon / fixity profile / fixity record 不保存或返回 raw URL、正文、字段值、脚本源码、prompt、completion、request input 或 API key；result ledger 私有保存 artifact storage key 以便恢复，API 不返回 raw storage key；limitations 明确 `single_synchronous_worker_tick`、`single_process_generated_learning_snapshot_export_worker_daemon`、`claim_token_not_returned`、`not_worker_daemon`、`compact_snapshot_artifact_writer_only`、`bounded_learning_snapshot_export_artifact_fixity_profile`、`bounded_learning_snapshot_export_artifact_fixity_record`、`compact_json_artifact_verification`、`raw_storage_key_not_returned`、`not_raw_sample_snapshot_writer`、`not_delta_table`、`not_lineage_server`、`not_raw_sample_warehouse`、`not_training_job` 和 `not_model_registry`。
- 测试：`test_process_claimed_learning_snapshot_export_work_item_records_result_and_completes`、`test_learning_snapshot_export_worker_tick_claims_processes_and_hides_raw_claim_token`、`test_run_generated_learning_snapshot_export_worker_daemon_ticks_without_claim_token`、`test_learning_snapshot_export_result_profile_returns_bounded_results`、`test_learning_snapshot_export_artifact_fixity_profile_verifies_compact_artifacts_without_raw_keys`、`test_record_learning_snapshot_export_artifact_fixity_persists_summary_without_raw_keys`、`test_generated_crawler_learning_snapshot_export_work_item_process_claimed_route_delegates_payload`、`test_generated_crawler_learning_snapshot_export_worker_tick_route_delegates_payload`、`test_main_generated_learning_snapshot_export_worker_daemon_prints_summary`、`test_docker_compose_defines_optional_generated_learning_snapshot_export_worker_profile`、`test_generated_crawler_learning_snapshot_export_result_profile_route_delegates_filters`、`test_generated_crawler_learning_snapshot_export_artifact_fixity_profile_route_delegates_filters`、`test_generated_crawler_learning_snapshot_export_artifact_fixity_record_route_delegates_payload` 和 `test_generated_learning_snapshot_export_results_table_exposes_compact_columns`。

### 12.74v 第三轮已实现：generated crawler recurring schedule capacity plan（迭代 72v）

承接 generated crawler automation plan，本轮对照 Dagster schedule partitioning 与 Temporal durable schedule / workflow boundary，增加只读 recurring schedule capacity plan，用于估算 AI 生成爬虫演进成站点/主题定期监控后的日运行量、URL budget、worker pressure 和 compact schedule row 容量，但仍不创建 automation request、不启动 schedule daemon、不执行 crawler、不训练模型。

- 新增 `GeneratedScriptRunService.recurring_schedule_capacity_plan()` 和 `GET /api/generated-scripts/recurring-schedule-capacity-plan`，响应 `dagster-temporal-inspired-generated-recurring-schedule-capacity-plan-v1`。
- plan 的 `schedule_model=site_topic_recurring_generated_crawler_runs`，按 `expected_site_count`、`topics_per_site`、`average_interval_hours`、`average_urls_per_run`、`average_schedule_row_bytes`、`worker_count` 和 `shard_count` 估算 `estimated_site_topic_schedule_count`、`estimated_daily_run_count`、`estimated_daily_url_budget`、daily schedule row bytes、worker assignment pressure 和 per-shard row/byte sizing。
- `schedule_row_shape` 只保留 site/topic/schedule/due bucket key、script id、generated spec version、last success bucket、next due watermark 和 priority bucket；`schedule_boundaries` 明确 trigger policy、dedupe key、compact cursor policy、learning feedback sink 和 manual review schedule activation gate。
- limitations 明确 `capacity_plan_only`、`not_schedule_daemon`、`not_workflow_runtime`、`not_run_launcher`、`not_automation_request_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_recurring_schedule_capacity_plan_sizes_site_topic_runs`、`test_generated_crawler_recurring_schedule_capacity_plan_rejects_invalid_inputs` 和 `test_generated_crawler_recurring_schedule_capacity_plan_route_delegates_inputs`。

### 12.74v.1 第三轮补强：generated crawler recurring schedule CronJob control plane（迭代 72v.1）

承接 recurring schedule capacity plan，本轮对照 Kubernetes CronJob 的 `concurrencyPolicy`、`startingDeadlineSeconds`、history limits 和 `.spec.timeZone`，把定期站点/主题爬虫的重叠运行、错过调度、时区与历史保留从隐含实现选择提升为只读 capacity plan evidence。

- 新增 `docs/external-project-research/kubernetes-cronjob/README.md`，记录 CronJob 对 generated crawler schedule control-plane 的启发。
- `GeneratedScriptRunService.recurring_schedule_capacity_plan()` 和 `GET /api/generated-scripts/recurring-schedule-capacity-plan` 新增参数 `concurrency_policy`、`starting_deadline_seconds`、`successful_history_limit`、`failed_history_limit` 和 `time_zone`。
- 响应新增 `cronjob_control_plane.profile=kubernetes-cronjob-inspired-generated-schedule-control-plane-v1`，输出 overlap policy、missed-run policy、retained history rows/bytes estimate 和 `scheduled_timestamp_field=due_at_bucket`。
- limitations 新增 `cronjob_control_plane_only`，明确当前仍不启动 schedule daemon、不创建 automation request、不执行 crawler、不推进 cursor。
- 测试继续覆盖 `test_generated_crawler_recurring_schedule_capacity_plan_sizes_site_topic_runs`、`test_generated_crawler_recurring_schedule_capacity_plan_rejects_invalid_inputs` 和 `test_generated_crawler_recurring_schedule_capacity_plan_route_delegates_inputs`。

### 12.74v.2 第三轮补强：generated crawler recurring schedule readiness profile（迭代 72v.2）

承接 deployment profile、automation plan、request ledger 和 recurring schedule capacity plan，本轮对照 Dagster schedules 与 Kubernetes CronJob activation gate，增加只读 recurring schedule readiness profile，用于在创建 request 或启动 worker 前查看 active generated crawler schedule candidates 是否已有 run-key ledger evidence、是否可安全进入下一步人工/worker 激活。

- 新增 `GeneratedScriptRunService.recurring_schedule_readiness_profile()` 和 `GET /api/generated-scripts/recurring-schedule-readiness-profile?limit=20`，响应 `dagster-kubernetes-cronjob-inspired-generated-recurring-schedule-readiness-profile-v1`。
- profile 从 `generated_crawler_automation_plan` 的 `schedule_candidates` 和 `generated_crawler_automation_requests` run-key ledger 派生，输出 `schedule_readiness.status`、ready / queued / blocked counts、`readiness_status_counts`、`request_status_counts`、bounded `schedule_profiles` 和 `activation_gate.profile=dagster-kubernetes-cronjob-inspired-generated-schedule-activation-gate-v1`。
- 每个 schedule profile 只保留 script id、latest run id、run key、deployment status、automation status、trigger、existing request status、readiness status 和 blockers；已有同 run key request 时返回 `already_queued` 和 `schedule_request_already_recorded`，不会写第二条 automation request。
- limitations 明确 `read_only_schedule_readiness_profile`、`derived_from_automation_plan`、`bounded_schedule_profiles`、`not_schedule_daemon`、`not_workflow_runtime`、`not_automation_request_creation`、`not_crawler_execution`、`not_persistent_cursor_store`、`not_auto_script_promotion`、`not_raw_validation_store`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_recurring_schedule_readiness_profile_checks_schedule_candidates_without_enqueueing`、`test_generated_crawler_recurring_schedule_readiness_profile_route_uses_bounded_limit` 和 `test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard`。

### 12.74v2 第三轮已实现：generated crawler monitoring window capacity plan（迭代 72v2）

承接 recurring schedule capacity plan，本轮对照 Dagster partition window 与 NATS JetStream pending/backlog 观察边界，增加只读 monitoring window capacity plan，用于估算站点/主题定期监控在一个 due window 内的待检查运行量、URL budget、worker pressure 和 compact monitoring row 容量，但仍不扫描 runtime due queue、不创建 automation request、不执行 crawler、不训练模型。

- 新增 `GeneratedScriptRunService.monitoring_window_capacity_plan()` 和 `GET /api/generated-scripts/monitoring-window-capacity-plan`，响应 `dagster-nats-inspired-generated-monitoring-window-capacity-plan-v1`。
- plan 的 `monitoring_model=site_topic_due_window_generated_crawler_monitoring`，按 `expected_site_count`、`topics_per_site`、`monitoring_window_hours`、`average_interval_hours`、`average_urls_per_run`、`average_monitoring_row_bytes`、`worker_count` 和 `shard_count` 估算 `estimated_due_run_count`、`estimated_due_url_budget`、window row bytes、worker assignment pressure 和 per-shard due row/byte sizing。
- `monitoring_row_shape` 只保留 site/topic/due window/schedule key、script id、generated spec version、last success bucket、next due bucket 和 quality gate status；`monitoring_boundaries.due_window_policy=bounded_due_window_scan_by_site_topic_hash`，request creation policy 明确 operator 或 scheduler 必须单独创建 request。
- limitations 明确 `capacity_plan_only`、`not_schedule_daemon`、`not_due_window_scan_runtime`、`not_automation_request_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_monitoring_window_capacity_plan_sizes_due_runs_without_request_creation`、`test_generated_crawler_monitoring_window_capacity_plan_rejects_invalid_inputs`、`test_generated_crawler_monitoring_window_capacity_plan_route_delegates_inputs` 和 `test_generated_crawler_monitoring_window_capacity_plan_route_rejects_invalid_inputs`。

### 12.74v3 第三轮已实现：generated crawler monitoring change evidence plan（迭代 72v3）

承接 monitoring window capacity plan，本轮对照 changedetection.io / urlwatch 的 watch filter 边界和 Evidently / whylogs compact monitoring 思路，增加只读 monitoring change evidence capacity plan，用于估算站点/主题定期监控在保留窗口内需要保存多少 compact change / drift evidence，但仍不保存 raw page text、raw field values 或整页 diff。

- 新增 `docs/external-project-research/changedetection-io/README.md`，记录目标区域选择、filter chain、变化前归一化和 notification/watch 边界对 generated crawler 定期监控的启发。
- 新增 `GeneratedScriptRunService.monitoring_change_evidence_plan()` 和 `GET /api/generated-scripts/monitoring-change-evidence-plan`，响应 `evidently-whylogs-inspired-generated-monitoring-change-evidence-plan-v1`。
- plan 的 `evidence_model=compact_site_topic_monitoring_change_and_drift_evidence`，按 `expected_site_count`、`topics_per_site`、`retained_monitoring_window_count`、`average_runs_per_monitoring_window`、`drift_candidate_rate`、`average_change_evidence_row_bytes` 和 `shard_count` 估算 `estimated_change_evidence_row_count`、`estimated_drift_review_candidate_count`、change evidence bytes/GiB 和 per-shard row/byte sizing。
- `change_evidence_row_shape` 只保留 site/topic/window/script/spec key，以及 content-change、saved-information delta、schema-validation delta、selector-drift、near-duplicate-rate、quality gate 和 recommended review action bucket；`monitoring_change_boundaries.drift_policy=windowed_aggregate_change_without_raw_page_text`，review sink 是 generated learning backlog 和 manual review。
- limitations 明确 `capacity_plan_only`、`not_runtime_drift_detector`、`not_schedule_daemon`、`not_due_window_scan_runtime`、`not_automation_request_creation`、`not_repair_job_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_monitoring_change_evidence_plan_sizes_compact_drift_rows`、`test_generated_crawler_monitoring_change_evidence_plan_rejects_invalid_inputs`、`test_generated_crawler_monitoring_change_evidence_plan_route_delegates_inputs` 和 `test_generated_crawler_monitoring_change_evidence_plan_route_rejects_invalid_inputs`。

### 12.74v4 第三轮已实现：generated crawler monitoring change evidence profile（迭代 72v4）

承接 monitoring change evidence capacity plan，本轮继续对照 changedetection.io / urlwatch 的 filter-before-diff 思路，把“变化证据”从纯容量估算推进到只读 runtime evidence profile。它仍不读取 raw diff 或页面正文，而是从最近 generated runs 已有 compact summaries 中派生低基数 bucket 和 bounded script profiles。

- 新增 `GeneratedScriptRunService.monitoring_change_evidence_profile()` 和 `GET /api/generated-scripts/monitoring-change-evidence-profile`，响应 `changedetection-urlwatch-inspired-generated-monitoring-change-evidence-profile-v1`。
- profile 按 script 比较 baseline/latest 的 useful text digest count、saved-information hit rate、schema validation failed expectation count、selector relocation needs-review/rejected count 和 near-duplicate storage pressure。
- 输出 `content_change_bucket_counts`、`saved_information_delta_bucket_counts`、`schema_validation_delta_bucket_counts`、`selector_drift_bucket_counts`、`near_duplicate_rate_bucket_counts`、`recommended_review_action_counts` 和 bounded `evidence_profiles`，每个 profile 只含 script/run id、delta、bucket、latest quality gate status 和 recommended review action。
- `change_evidence_policy.normalization_reference=changedetection-urlwatch-filter-before-diff`，`raw_diff_persisted=false`；limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_evidence_profiles`、`not_runtime_drift_detector`、`not_schedule_daemon`、`not_automation_request_creation`、`not_repair_job_creation`、`not_crawler_execution`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_page_text_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`。
- 测试：`test_monitoring_change_evidence_profile_compares_compact_run_summaries_without_raw_payloads`、`test_generated_crawler_monitoring_change_evidence_profile_route_uses_bounded_limit` 和 route mount 覆盖。

### 12.74w 第三轮已实现：generated crawler saved-field coverage plan（迭代 72w）

承接 generated crawler learning snapshot manifest plan，本轮对照 Singer catalog/field stream metadata 与 Great Expectations field-level validation evidence，增加只读 saved-field coverage capacity plan，用于估算 generated crawler 是否持续保存有用字段的 compact evidence 容量，但仍不保存 raw field values、不训练模型、不创建 repair job、不执行 crawler。

- 新增 `GeneratedScriptRunService.saved_field_coverage_plan()` 和 `GET /api/generated-scripts/saved-field-coverage-plan`，响应 `singer-great-expectations-inspired-generated-saved-field-coverage-plan-v1`。
- plan 的 `coverage_model=compact_saved_field_presence_and_quality_evidence`，按 `expected_run_count`、`average_declared_field_count`、`observed_field_coverage_rate`、`average_field_evidence_row_bytes`、`retained_evidence_window_count` 和 `shard_count` 估算 declared field observations、`estimated_observed_field_evidence_count`、`estimated_missing_field_evidence_count`、retained evidence rows、总 TiB 和 per-shard row/byte sizing。
- `field_evidence_row_shape` 只保留 script id、field name hash、evidence window、schema version、presence/missing/non-empty/validation counters、template-noise bucket 和 saved-record bucket；`coverage_boundaries.evidence_source=saved_information_summary_and_schema_validation_field_summary`，missing field policy 是 aggregate field presence gap without raw values，quality gate 仍是 manual review before spec/script promotion。
- limitations 明确 `capacity_plan_only`、`not_runtime_field_store`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_text_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_saved_field_coverage_plan_sizes_compact_field_evidence`、`test_generated_crawler_saved_field_coverage_plan_rejects_invalid_inputs`、`test_generated_crawler_saved_field_coverage_plan_route_delegates_inputs` 和 `test_generated_crawler_saved_field_coverage_plan_route_rejects_invalid_inputs`。

### 12.74x 第三轮已实现：generated crawler structured metadata scorecard（迭代 72x）

承接 generated crawler useful-information review，本轮对照 extruct 的 embedded structured metadata extraction，把 JSON-LD / Microdata / RDFa / OpenGraph / Microformats / Dublin Core 这类网页内嵌 facts 纳入只读 compact evidence，但仍不引入 runtime dependency、不保存 raw metadata values。

- 新增 `docs/external-project-research/extruct/README.md`，记录 extruct 对 JSON-LD、Microdata、RDFa、OpenGraph、Microformats 和 Dublin Core 的支持，以及它与 WebArchiver generated crawler 保存策略的边界差异。
- 新增 `structured_metadata_summary.profile=extruct-inspired-generated-structured-metadata-summary-v1`，从 trial result 的 `result.structured_metadata` / `result.embedded_metadata` / `result.extruct` 读取 supported vocabulary bucket，只统计 vocabulary、type、field names 和 counts。
- 新增 `GeneratedScriptRunService.structured_metadata_scorecard()` 和 `GET /api/generated-scripts/structured-metadata-scorecard`，响应 `extruct-inspired-generated-structured-metadata-profile-v1`。
- scorecard 输出 input/profiled/unprofiled run counts、trial / successful trial counts、structured metadata hit rate、item count、vocabulary counts、bounded type profiles 和 bounded field profiles。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`not_raw_metadata_store`、`not_raw_metadata_values`、`not_entity_resolution`、`not_schema_org_validation`、`not_auto_script_promotion` 和 `raw_urls_not_returned`；因此它不返回 raw metadata values、raw URL、raw title、raw author 或 page text，也不是 schema.org validator、entity resolver 或自动脚本晋升器。
- 测试：`test_structured_metadata_scorecard_aggregates_extruct_style_metadata_without_raw_values`、`test_list_structured_metadata_scorecard_returns_recent_compact_profile` 和 route mount 覆盖。

### 12.74y 第二轮补强：frontier scope profile（迭代 72y）

承接 Heritrix-inspired frontier queue summary 和 decision rule evidence，本轮继续对照 Heritrix decide rules / sheets，把 scope 边界从单个 selected/candidate item 扩展为只读 aggregate profile。目标是让十亿级 URL frontier 在启用更细站点策略前，先有 compact scope 观测面，而不是把 scope 决策混在 raw URL 列表或完整队列 dump 中。

- 更新 `docs/external-project-research/heritrix3/README.md`，补充 decide rules 的 ACCEPT / REJECT / PASS 语义和 sheets 的 SURT / domain / path overlay 启发。
- 新增 `FrontierRunner.frontier_scope_profile()` 和 `GET /api/frontier/scope-profile?limit=100`，响应 `heritrix-inspired-frontier-scope-profile-v1`。
- profile 从 bounded runtime projection 聚合 `scope_decision_counts`、`scope_rule_profiles`、`suppression_hint_profiles` 和 `reason_tag_profiles`，把当前 status、domain eligibility、suppression 和 time 规则压缩为 `in_scope_ready`、`in_scope_waiting`、`out_of_scope`、`terminal` 和 `unknown`。
- `scope_policy.reference=heritrix_decide_rules_and_sheets`，`decide_rule_vocabulary=["ACCEPT","REJECT","PASS"]`，并把 future site-specific overlay 明确记录为 `future_surt_domain_path_sheet_policy`。
- limitations 明确 `compact_profile_only`、`bounded_projection_only`、`not_heritrix_bdb_frontier`、`not_scope_enforcement`、`not_site_specific_sheet_runtime` 和 `raw_urls_not_returned`；因此它不返回 raw URL、不改变调度、不执行 scope enforcement，也不是 Heritrix BDB frontier 或 site-specific sheet runtime。
- 测试：`test_frontier_scope_profile_summarizes_scope_without_raw_urls`、`test_frontier_scope_profile_route_delegates_to_runner` 和 route mount 覆盖。

### 12.74z 第一主线补强：artifact missing-reference profile（迭代 72z）

承接 content-addressed artifact lifecycle，本轮对照 Amazon S3 Inventory 的 object metadata manifest / Batch Operations 边界，以及 Apache Ozone Recon / namespace 管理启发，补齐“DB 仍引用但对象库存缺失”的反向审计面。此前已有 orphan object audit（storage key 不再被 DB 引用）和 reference profile（哪些 key 被多少 row 引用），但缺少 active DB references left join storage inventory 的 missing-object surface。

- 更新 `docs/external-project-research/amazon-s3-inventory/README.md` 和 `docs/external-project-research/apache-ozone/README.md`，记录 active DB references left join storage inventory / namespace recon 的落地边界。
- 新增 `artifact_storage_missing_reference_profile()`，响应 `s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1`。
- 新增 HTTP `GET /api/captures/artifact-storage-missing-reference-profile?prefix=get-artifacts/&limit=50` 和 CLI `storage-audit --missing-reference-profile --prefix get-artifacts/ --limit 50`。
- profile 输出 `active_reference_count`、`distinct_referenced_storage_key_count`、`stored_key_count`、`missing_reference_count`、`missing_storage_key_count`、`missing_reference_kind_counts`、bounded `missing_references` 和 `missing_reference_key_truncated`。
- 每个 missing reference 只包含 storage key、GET/POST/pending response reference counts、referenced bytes 和 unknown-size reference count；不返回 raw URL、不读取 payload bytes。
- limitations 明确 `metadata_only`、`payload_bytes_not_read`、`live_listing_required`、`not_inventory_manifest_reader`、`not_cross_page_consistent_snapshot`、`not_payload_fixity_verification`、`not_repair_execution` 和 `raw_urls_not_returned`；因此它是 operator audit surface，不是 object repair runtime、payload fixity verifier、inventory manifest parser 或删除执行器。
- 测试：`test_artifact_storage_missing_reference_profile_finds_active_db_references_without_objects`、`test_artifact_storage_missing_reference_profile_route_returns_compact_profile`、`test_parser_includes_storage_missing_reference_profile_mode`、`test_main_storage_audit_missing_reference_profile_prints_report_and_closes_session` 和 route mount 覆盖。

### 12.75z 第二主线补强：frontier generate readiness profile（迭代 73z）

本轮新增 Apache Nutch 研究记录，重点借鉴 generate / fetchlist 边界：从 CrawlDb 中按 due time、状态、score/filter 和 top-N 生成有限抓取批次，fetcher 不直接扫描完整 frontier。WebArchiver 当前已有 `frontier_ready_queue` hot queue、runtime projection、topic score、branch yield 和 strategy activation gate，但缺少一个只读 surface 解释“如果现在 generate fetchlist，哪些 URL 会进 top-N，哪些因状态/未来 eligible time/topic floor 等被跳过”。

- 新增 `docs/external-project-research/apache-nutch/README.md`，记录 Nutch generate / CrawlDb / ScoringFilter 对 WebArchiver 第二主线的启发。
- 新增 `FrontierRunner.frontier_generate_readiness_profile()`，响应 `nutch-inspired-frontier-generate-readiness-profile-v1`。
- 新增 HTTP `GET /api/frontier/generate-readiness-profile?limit=100&top_n=25&min_topic_score=50`。
- profile 输出 `eligible_candidate_count`、`fetchlist_candidate_count`、`fetchlist_truncated`、`skip_reason_counts`、`status_counts`、`candidate_score_summary` 和 bounded `fetchlist_candidates`。
- `fetchlist_candidates` 只返回 URL id、canonical / host hash prefix、status、priority/topic/uncertainty/branch-yield score、render flag 和 next eligible time；不返回 raw URL。
- limitations 明确 `compact_profile_only`、`bounded_projection_only`、`not_nutch_crawldb_segment_generator`、`not_full_frontier_queue`、`not_live_claim`、`not_fetch_segment_writer` 和 `raw_urls_not_returned`；因此它是 operator readiness audit，不是 live claim、segment writer 或完整 frontier queue。
- 测试：`test_frontier_generate_readiness_profile_summarizes_due_topn_without_raw_urls`、`test_frontier_generate_readiness_profile_route_delegates_to_runner` 和 route mount 覆盖。

### 12.76z 第三主线补强：generated selector robustness scorecard（迭代 74z）

承接 Robula+ robust locator research 和 Scrapling adaptive scraping / automatch research，本轮把 selector artifact 从“运行后 drift / repair feedback”再前移一层：在 selector 失效前，对 Generated Spec selector artifacts 做 compact robustness lint，帮助 reviewer 判断哪些 AI 生成脚本的 selector 过脆。

- 更新 `docs/external-project-research/robula-plus/README.md` 和 `docs/external-project-research/scrapling/README.md`，记录 selector robustness scorecard 落地边界。
- 新增 `GeneratedScriptRunService.selector_robustness_scorecard()` 和 HTTP `GET /api/generated-scripts/selector-robustness-scorecard?limit=20`。
- profile 为 `robula-scrapling-inspired-generated-selector-robustness-profile-v1`，读取 recent run `generation_json` 中的 selector artifacts，但响应只返回 compact counts / risk labels / field profiles。
- 输出 selector artifact / primary selector / fingerprint / fallback counts、robust artifact rate、`risk_counts` 和 bounded `field_profiles`。
- risk label 包含 missing primary selector、missing selector fingerprint、missing fallback selector、missing DOM region、missing/low confidence threshold、absolute XPath、positional selector 和 dynamic-token-heavy selector。
- limitations 明确 `heuristic_selector_lint_only`、`not_robula_xpath_generator`、`not_scrapling_automatch_runtime`、`not_selector_relocation_runtime`、`not_auto_selector_promotion`、`raw_selectors_not_returned`、`raw_dom_not_returned`、`raw_urls_not_returned` 和 `raw_field_values_not_returned`；因此它是 selector artifact review surface，不生成 locator、不执行自愈、不自动采用 selector 或晋升脚本。
- 测试：`test_selector_robustness_scorecard_lints_artifacts_without_raw_selectors`、`test_list_selector_robustness_scorecard_returns_recent_compact_profile` 和 route mount 覆盖。

### 12.77z 第二主线补强：tiered URL-seen static filter plan（迭代 75z）

承接 RedisBloom / RocksDB Bloom filter URL-seen capacity plan，本轮继续检索 RocksDB Ribbon filter、Xor filter 和 Binary fuse filter。新的结论是：十亿级 URL-seen 不应只规划一个长期增长的 mutable Bloom tier。在线新 URL 仍适合 hot mutable Bloom，但 checkpoint 后的历史 digest segment 更适合 sealed static filter，以降低长期内存和 lookup footprint。

- 新增 `docs/external-project-research/xor-binary-fuse-filters/README.md`，记录 RocksDB Ribbon filter、Xor filter 和 Binary fuse filter 对 sealed URL-seen segment 的启发。
- 新增 `scheduler.url_identity.frontier_tiered_seen_filter_plan()` 和 HTTP `GET /api/frontier/tiered-seen-filter-plan?expected_url_count=1000000000&hot_mutable_url_count=50000000&false_positive_rate=0.01&shard_count=1024&sealed_segment_count=256`。
- profile 为 `ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1`，输出 all-mutable Bloom baseline、hot mutable Bloom shard sizing、sealed Ribbon / Xor / Binary fuse filter candidate segment sizing、recommended hot Bloom + sealed Ribbon tier 的 `bytes_saved_vs_all_mutable_bloom`、`relative_byte_saving` 和 false-positive budget。
- 默认参数下，recommended tier 会把 5000 万 hot URL 留在 mutable Bloom，把 9.5 亿 cold URL 规划为 256 个 sealed static segments；响应显式记录 `dedupe_boundaries.authoritative_store_required=true`，表示 possibly-present 结果必须先查 authoritative digest store，不能直接永久 suppress URL。
- limitations 明确 `capacity_plan_only`、`not_url_seen_store`、`not_runtime_membership_check`、`not_filter_builder`、`not_sealed_segment_writer`、`false_positive_possible`、`static_filters_require_rebuild_for_new_keys`、`not_content_seen_fingerprint` 和 `raw_urls_not_returned`；因此它只是 tiered URL-seen capacity plan，不构建 filter、不写 sealed segment、不执行 runtime membership check，也不替代 content-seen / useful-text duplicate evidence。
- 测试：`test_frontier_tiered_seen_filter_plan_splits_hot_bloom_from_sealed_static_filters`、`test_url_tiered_seen_filter_plan_returns_compact_capacity_diagnostic`、`test_url_tiered_seen_filter_plan_rejects_invalid_request` 和 route mount 覆盖。

### 12.78z 第一主线补强：payload preservation replica quorum plan（迭代 76z）

承接 payload fixity sample plan 和 artifact storage inventory audit，本轮对照 LOCKSS 的 Archival Unit、preservation network、audit and repair protocol 与 consensus thresholds，把“长期保存”从单副本 bounded fixity sample 扩展为只读多副本 quorum audit / repair queue capacity plan。目标是让 operator 能估算十亿级 payload objects 在 N 副本、可容忍部分副本不可用时，需要多少 quorum digest reads、payload reads、audit manifest rows 和 repair queue 空间；它仍不是 LOCKSS runtime、replicator 或 repair executor。

- 新增 `docs/external-project-research/lockss/README.md`，记录 LOCKSS 对 multi-replica preservation、audit and repair、consensus thresholds、repair 和 access/preservation 分离的启发。
- 新增 `capture_preservation_replica_quorum_plan()` 和 HTTP `GET /api/captures/preservation-replica-quorum-plan`。
- profile 为 `lockss-inspired-payload-preservation-replica-quorum-plan-v1`，`preservation_model=multi_replica_payload_fixity_quorum_with_bounded_repair_queue`。
- plan 按 `expected_payload_object_count`、`average_payload_bytes`、`replica_count`、`tolerated_unavailable_replicas`、`quorum_audit_interval_days`、`average_audit_row_bytes`、`expected_repair_candidate_rate`、`average_repair_queue_row_bytes` 和 `shard_count` 估算 single-replica / replicated payload bytes、`quorum_replica_count`、`quorum_margin_replicas`、`daily_quorum_digest_reads`、daily quorum payload read bytes、compact audit manifest bytes、`estimated_daily_repair_candidate_count` 和 per-shard audit rows。
- `quorum_audit.manifest_row_shape` 只保存 audit day、payload digest prefix、replica set id、object digest、replica digest counts、quorum status 和 repair candidate；不保存 raw URL、payload bytes 或 artifact path。
- limitations 明确 `capacity_plan_only`、`not_runtime_replicator`、`not_runtime_quorum_protocol`、`not_lockss_poll_daemon`、`not_repair_execution`、`not_storage_inventory_reader`、`not_warc_writer`、`not_wacz_builder`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。
- 测试：`test_capture_preservation_replica_quorum_plan_sizes_quorum_audit_and_repair_queue`、`test_capture_preservation_replica_quorum_plan_rejects_invalid_inputs`、`test_preservation_replica_quorum_plan_route_returns_capacity_descriptor`、`test_preservation_replica_quorum_plan_route_rejects_invalid_inputs` 和 route mount 覆盖。

### 12.79z 第二主线补强：global ready-queue topic claim order（迭代 77z）

承接 ready-queue-first frontier、topic / branch-yield ordering 与 Scrapy / Frontera 的 scheduler-owned priority queue 边界，本轮修正无 shard filter 的 claim-preview / claim-next 排序：旧顺序把 `shard_id` 放在所有排序字段前，适合 shard-local worker hot-key scan，但会让全局 caller 长期偏向低编号 shard。新的行为保留 shard-bound hot-key order，同时为全局 scan 使用 topic-aware ready order。

- 新增 `_ready_queue_claim_ordering()` 和 `_ready_queue_claim_order_policy()`，让 `FrontierRunner.frontier_ready_queue_claim_preview()` 与 `claim_next_frontier_ready_queue_item()` 共用同一 claim-order contract。
- 显式 `shard_id` 或 worker active lease 收敛到单 shard 时，`claim_order_policy.scope=single_shard_hot_key_order`，顺序为 `shard_id + ready_bucket + topic_score_bucket DESC + branch_yield_score DESC + ready_at + priority_desc + url_id`，继续匹配 `ix_frontier_ready_queue_topic_claim_ordering`。
- 无 shard filter 或 worker 拥有多个 shard 时，`claim_order_policy.scope=global_ready_bucket_topic_order`，顺序为 `ready_bucket + topic_score_bucket DESC + branch_yield_score DESC + ready_at + priority_desc + shard_id + url_id`，`fairness_policy=shard_id_tie_breaker_only_to_avoid_low_shard_bias`。
- 新增迁移 `0045_add_global_ready_queue_claim_ordering` 和 ORM index `ix_frontier_ready_queue_global_topic_claim_ordering`，为全局 topic-aware claim / preview 提供匹配索引。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、Scrapy / Frontera / Bigtable-HBase-Cassandra external research notes，明确这是调度层 claim order 的改进，不是单 SQL dequeue、worker daemon 或 exactly-once commit。
- 测试：`test_frontier_ready_queue_claim_preview_uses_shard_hot_key_order_when_shard_scoped`、`test_frontier_ready_queue_claim_preview_uses_global_topic_order_without_shard_bias`、`test_claim_next_frontier_ready_queue_item_uses_shard_hot_key_order_when_shard_scoped`、`test_claim_next_frontier_ready_queue_item_uses_global_topic_order_without_shard_bias`、`test_frontier_ready_queue_global_claim_ordering_migration_metadata` 和 documentation baseline 覆盖。

### 12.80z 第二主线补强：frontier crawl trap pressure profile（迭代 78z）

承接 BUbiNG crawl trap resistance 和 Heritrix scope review，本轮把 query/search/calendar 等 crawl-trap evidence 单独做成只读 operator profile。目标是让 operator 能看到 bounded projection 内 trap pressure，而不是把“爬虫陷阱”和“主题不相关”混成同一个负样本。

- 新增 `FrontierRunner.frontier_crawl_trap_pressure_profile()` 和 HTTP `GET /api/frontier/crawl-trap-pressure-profile?limit=100`。
- profile 为 `bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1`，输入来自 `runtime_frontier_projection`，用内部 `limit + 1` probe 输出 `sample_truncated`，但实际只聚合前 `limit` 条。
- 响应聚合 `trap_candidate_count`、`trap_candidate_rate`、`trap_signal_profiles`、`trap_reason_tag_profiles`、`trap_suppression_hint_profiles`、`trap_path_class_profiles` 和整体 `path_class_profiles`。
- `trap_policy.classification_boundary=crawl_trap_evidence_not_topic_negative_label`，明确 `query_trap`、`search`、`calendar-trap`、`query-trap`、`search-results` 等 evidence 只代表 crawl trap pressure，不写 topic negative label。
- limitations 明确 `compact_profile_only`、`bounded_projection_only`、`not_full_frontier_queue`、`not_trap_classifier_training`、`not_topic_relevance_label`、`not_auto_suppression_update` 和 `raw_urls_not_returned`，因此它不会训练 trap classifier、自动改 suppression 或返回 raw URL / query 参数。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、BUbiNG 和 Heritrix3 external research notes。
- 测试：`test_frontier_crawl_trap_pressure_profile_summarizes_traps_without_raw_urls`、`test_frontier_crawl_trap_pressure_profile_route_delegates_to_runner` 和 route mount / documentation baseline 覆盖。

### 12.81z 第一主线补强：OCFL-inspired artifact lifecycle plan（迭代 79z）

承接 BagIt/WACZ fixity manifest plan、S3 Inventory / Ozone missing-reference audit 和 LOCKSS-inspired preservation quorum plan，本轮对照 OCFL / Oxford Common File Layout 的 storage root、`inventory.json`、inventory digest sidecar 和 versioned object vocabulary，把 content-addressed artifact payload 的长期 lifecycle 从删除计划补强为只读 preservation inventory control-plane capacity plan。关键边界是：WebArchiver 不声明每个 payload 都是完整 OCFL object；十亿级 payload 不应为每个 payload 生成 object root、inventory 和 sidecar，而应继续保留 content-addressed payload keys，并按 shard/segment 写 inventory sidecars。

- 新增 `docs/external-project-research/ocfl/README.md`，记录 OCFL storage root、object root、`inventory.json`、inventory digest sidecar、version directories、manifest/state 和 digest algorithm 对 WebArchiver 的启发。
- 新增 `artifact_storage_ocfl_lifecycle_plan()`、CLI `storage-audit --ocfl-lifecycle-plan` 和 HTTP `GET /api/captures/artifact-storage-ocfl-lifecycle-plan`。
- profile 为 `ocfl-inspired-content-addressed-artifact-lifecycle-plan-v1`，`lifecycle_model=content_addressed_payload_objects_plus_sharded_ocfl_inventory_sidecars`。
- plan 按 `expected_payload_object_count`、`average_payload_bytes`、`inventory_segment_object_count`、`average_inventory_entry_bytes` 和 `shard_count` 估算 payload bytes/TiB、`estimated_inventory_segment_count`、`estimated_inventory_manifest_bytes`、`estimated_inventory_digest_sidecar_bytes`、`estimated_inventory_total_bytes`、per-shard payload object count 和 per-shard inventory segment count。
- `storage_root_layout` 记录 `root_conformance_declaration=0=ocfl_1.1`、payload key shape、`inventory_segment_key_shape=artifact-inventory/{shard_id}/{segment_id}/inventory.json` 和 `inventory_digest_sidecar=inventory.json.sha256`。该 sha256 sidecar 与项目内 content-addressed identity 保持一致，因此这里是 OCFL-inspired vocabulary，不是完整 OCFL conformance claim。
- `ocfl_inspired_inventory_policy.object_inventory=sharded_inventory_segments_not_one_ocfl_object_per_payload`；per-payload OCFL object baseline 只作为对照，输出 `avoid_per_payload_ocfl_object_at_billion_scale`。
- deletion safety gates 继续引用 `content-addressed-artifact-reference-profile-v1`、`s3-inventory-ozone-inspired-artifact-missing-reference-profile-v1`、`content-addressed-artifact-immutable-write-policy-audit-v1`、`content-addressed-artifact-deletion-plan-v1` 和 `content-addressed-artifact-deletion-approval-status-v1`；该 plan 本身不执行删除。
- limitations 明确 `capacity_plan_only`、`metadata_only`、`not_ocfl_runtime_writer`、`not_ocfl_validator`、`not_per_payload_ocfl_object_layout`、`not_storage_inventory_reader`、`not_delete_execution`、`payload_bytes_not_read`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 OCFL research note。
- 测试：`test_artifact_storage_ocfl_lifecycle_plan_sizes_sharded_inventory_sidecars_without_payload_reads`、`test_artifact_storage_ocfl_lifecycle_plan_rejects_invalid_inputs`、`test_artifact_storage_ocfl_lifecycle_plan_route_returns_capacity_plan`、`test_parser_includes_storage_ocfl_lifecycle_plan_mode`、`test_main_storage_audit_ocfl_lifecycle_plan_prints_report_and_closes_session`、`test_main_storage_audit_ocfl_lifecycle_plan_rejects_delete_mode` 和 route mount / documentation baseline 覆盖。

### 12.82z 第二主线补强：URLFrontier-inspired frontier service contract plan（迭代 80z）

承接 ready-queue claim、worker tick 和 result commit ledger，本轮对照 crawler-commons URLFrontier 的 `GetURLs`、`SetURLs`、`ListQueues` 和 `DeleteQueue` proto vocabulary，把 WebArchiver frontier 的 future service contract 先落成只读 capacity / boundary plan。关键边界是：当前不新增 gRPC runtime、不接入外部 frontier backend、不开放 raw URL batch GetURLs；`FrontierRunner` 仍是 authoritative runtime。

- 新增 `docs/external-project-research/url-frontier/README.md` 落地记录，并把 `url-frontier/` 加入 external research index 的第二主线。
- 新增 `scheduler.url_identity.frontier_service_contract_plan()` 和 HTTP `GET /api/frontier/service-contract-plan?expected_fetches_per_second=1000000&worker_count=2000&get_urls_batch_size=100&average_discovered_urls_per_fetch=20&average_get_url_entry_bytes=160&average_set_url_event_bytes=192&shard_count=1024`。
- profile 为 `urlfrontier-inspired-frontier-service-contract-plan-v1`，`contract_model=frontier_service_pull_geturls_push_seturls`，`external_reference=crawler_commons_url_frontier_grpc_geturls_seturls`。
- plan 估算 `estimated_get_urls_requests_per_second`、result/discovery/SetURLs event rates、GetURLs response bytes、SetURLs request bytes、daily TiB、per-worker request pressure 和 per-shard event pressure。
- `GetURLs` 当前映射到 `GET /api/frontier/ready-queue/claim-preview`、`POST /api/frontier/ready-queue/claim-next` 和 `POST /api/frontier/worker-tick`；`SetURLs` 当前映射到 `frontier_result_commit`、`frontier_attempts.result_json`、`topic_frontier_states` 和 `discovered_url_upsert_path`；`ListQueues` / `DeleteQueue` 只映射到 crawl job control plane，不声明 URLFrontier queue admin。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_grpc_service`、`not_urlfrontier_implementation`、`not_batch_geturls_runtime`、`not_seturls_ingest_runtime`、`not_frontier_backend_replacement`、`not_worker_auth_protocol` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 URLFrontier external research note。
- 测试：`test_frontier_service_contract_plan_sizes_urlfrontier_geturls_seturls_boundary`、`test_frontier_service_contract_plan_rejects_invalid_request`、route mount 和 documentation baseline 覆盖。

### 12.83z 第二主线补强：host politeness token-bucket capacity plan（迭代 81z）

承接 host budget runtime gate、Scrapy AutoThrottle-inspired host pacing profile、ready queue claim 和 URLFrontier service contract，本轮对照 Scrapy download slots / AutoThrottle、Heritrix politeness、crawler4j fixed politeness delay、BUbiNG per-host politeness 和 Mercator front/back queues，把十亿级 URL / 千万级 active host 下的 politeness state 先落成只读 token-bucket capacity plan。关键边界是：当前不新增 runtime token bucket，不改变 `host_budget_states`，不把 token check 接入 ready queue claim。

- 新增 `docs/external-project-research/crawler4j/README.md`，记录 crawler4j `CrawlConfig.setPolitenessDelay()`、controller/crawler/robots 分层和 resumable crawling 对 WebArchiver host politeness control plane 的启发。
- 新增 `scheduler.url_identity.frontier_host_politeness_token_bucket_plan()` 和 HTTP `GET /api/frontier/host-politeness-token-bucket-plan?expected_active_host_count=10000000&expected_fetches_per_second=1000000&target_concurrency_per_host=1.0&minimum_delay_ms=1000&average_latency_ms=1000&max_tokens_per_host=4&average_state_row_bytes=160&shard_count=4096&refill_interval_seconds=60`。
- profile 为 `scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1`，`pacing_model=host_slot_token_bucket_with_lazy_refill`。
- plan 估算 latency-limited / delay-limited / effective per-host fetch rate、required concurrently fetchable hosts、required host coverage fraction、compact host state bytes、token debits/sec、lazy refill evaluations/sec、periodic refill anti-pattern、claim state bytes/day 和 per-shard host/fetch/byte pressure。
- `state_row_shape` 只保存 `host_hash_prefix`、scheme、policy scope、token/refill/cooldown/latency/yield/robots/status 字段；`raw_host_persisted=false`、`raw_url_persisted=false`。
- `runtime_mapping` 明确当前运行时仍是 `host_budget_states`、`apex_domains` 和 `frontier_ready_queue`；future claim gate 才会是 `token_available_and_next_available_at_before_ready_row_claim`。
- limitations 明确 `capacity_plan_only`、`not_runtime_token_bucket`、`not_autothrottle_controller`、`not_host_budget_mutation`、`not_ready_queue_claim_gate`、`not_robots_fetcher`、`not_worker_lease`、`raw_hosts_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 crawler4j research note。
- 测试：`test_frontier_host_politeness_token_bucket_plan_sizes_host_slot_state`、`test_host_politeness_token_bucket_plan_returns_capacity_diagnostic`、`test_host_politeness_token_bucket_plan_rejects_invalid_request`、route mount 和 documentation baseline 覆盖。

### 12.84z 第二主线补强：refetch due-window capacity plan（迭代 83z）

承接 `FrontierStrategyDescriptor.refetch_policy`、`topic_frontier_states.revisit_after`、`topic_frontier_states.next_eligible_at`、ready bucket scan pressure 和 ready queue claim ordering，本轮对照 Apache Nutch `FetchSchedule` / `AdaptiveFetchSchedule` 与 Apache StormCrawler status stream / next fetch date vocabulary，把十亿级 revisit URL 的 due-window refetch pressure 先落成只读 capacity / boundary plan。关键边界是：当前不实现 AdaptiveFetchSchedule runtime，不接入 HTTP 304 / ETag / Last-Modified validator，不做 content signature changed / not-modified 判断，不扫描或突变 runtime ready queue。

- 更新 `docs/external-project-research/apache-nutch/README.md` 和 `docs/external-project-research/apache-stormcrawler/README.md`，并在 external research index 标记 Nutch / StormCrawler 的 refetch due-window capacity plan 落地。
- 新增 `scheduler.url_identity.frontier_refetch_due_window_plan()` 和 HTTP `GET /api/frontier/refetch-due-window-plan?expected_revisit_url_count=1000000000&due_window_seconds=86400&average_refetch_interval_seconds=604800&ready_bucket_seconds=300&shard_count=1024&average_due_row_bytes=128&target_page_size=1000&expected_changed_rate=0.2`。
- profile 为 `nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1`，`refetch_model=crawldb_fetch_time_plus_ready_bucket_due_window`，`external_references` 包含 `nutch_fetchschedule_shouldfetch_fetch_time_interval`、`nutch_adaptive_fetchschedule_changed_notmodified_interval_adjustment` 和 `stormcrawler_status_stream_next_fetch_date`。
- plan 估算 `estimated_due_url_count`、`estimated_due_url_fraction`、`estimated_refetches_per_second`、`estimated_due_index_bytes`、`estimated_due_index_gibibytes`、`estimated_changed_url_count`、`estimated_unchanged_url_count`、per-shard due URL/bytes/refetches/sec，以及 `ready_bucket_scan.estimated_due_rows_per_ready_bucket_total`、`ready_bucket_scan.estimated_due_rows_per_ready_bucket_per_shard`、`ready_bucket_scan.estimated_pages_per_ready_bucket_per_shard` 和 `ready_bucket_scan.scan_pressure`。
- `adaptive_refetch_state` 映射当前 `FrontierStrategyDescriptor.refetch_policy`、`topic_frontier_states.next_eligible_at` 和 `topic_frontier_states.revisit_after`，并把 `http_304_not_modified`、`etag_last_modified_validator`、`payload_digest_or_readable_text_signature_delta`、`changed`、`not_modified`、host-specific min/max interval 和 topic priority floor 记录为 future adjustment inputs。
- `due_row_shape.keys=["shard_id", "ready_bucket", "next_eligible_at_ms", "topic_score_bucket", "url_id"]`，values 只保存 crawl status、revisit hint、interval bucket、last fetch status bucket、content signature prefix 和 host hash prefix；`raw_url_persisted=false`、`payload_persisted=false`、`raw_page_text_persisted=false`。
- `runtime_mapping.current_tables=["topic_frontier_states", "frontier_ready_queue", "frontier_attempts"]`，selection gate 是 `next_eligible_at_less_than_or_equal_now_before_ready_row_claim`；它只是把当前 runtime 字段投影到 future due-window scanner 设计，不写入或消费 ready queue。
- limitations 明确 `capacity_plan_only`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_runtime_due_window_scanner`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index、Apache Nutch 和 Apache StormCrawler research notes。
- 测试：`test_frontier_refetch_due_window_plan_sizes_revisit_due_pressure`、`test_url_refetch_due_window_plan_returns_compact_capacity_diagnostic`、`test_url_refetch_due_window_plan_rejects_invalid_request`、route mount 和 documentation baseline 覆盖。

### 12.85z 第二主线补强：OPIC cash capacity plan（迭代 84z）

承接 topic-aware ready queue、host/topic/priority bucket、frontier refetch due-window 和 link graph aggregate，本轮对照 OPIC（Online Page Importance Computation）论文与 Apache Nutch `OPICScoringFilter` / `CrawlDatum.getScore()` scoring boundary，把 URL 级 online page-importance cash state 先落成只读 capacity / contract plan。关键边界是：当前不实现 runtime OPIC scoring filter，不持久 cash，不传播 outlink cash delta，不改 priority 公式，也不创建完整 link matrix 或 PageRank batch。

- 更新 `docs/external-project-research/opic/README.md`，补充 Nutch OPIC scoring filter、`CrawlDatum.getScore()` generate sort value、inlink score update 和“不存完整 link matrix”的 WebArchiver 落地边界。
- 新增 `scheduler.url_identity.frontier_opic_cash_capacity_plan()` 和 HTTP `GET /api/frontier/opic-cash-capacity-plan?expected_url_count=1000000000&expected_fetches_per_day=100000000&average_outlinks_per_fetch=40&average_cash_state_row_bytes=96&average_propagation_event_row_bytes=64&propagation_event_retention_days=3&cash_priority_bucket_count=64&shard_count=4096&target_updates_per_second_per_shard=500`。
- profile 为 `opic-nutch-inspired-frontier-cash-capacity-plan-v1`，`importance_model=online_page_importance_cash_state_without_link_matrix`，`external_references` 包含 `opic_adaptive_online_page_importance_computation` 和 `apache_nutch_opicscoringfilter`。
- plan 估算 `estimated_daily_propagation_event_count`、`estimated_retained_propagation_event_count`、`estimated_priority_bucket_row_count`、cash state bytes、propagation event bytes、priority bucket bytes、total GiB、per-shard cash state rows、per-shard daily propagation events 和 updates/sec pressure。
- `cash_state_row_shape` 只保留 `url_id`、`opic_shard_id`、fixed-point cash、cash bucket、last cash update day、last distributed fetch id、incoming update count bucket、topic score bucket 和 priority score bucket；`propagation_event_shape` 只保留 source fetch day、target URL id、source URL id hash prefix、cash delta、source outlink count bucket、source topic score bucket 和 source capture status bucket。
- `scheduling_contract` 明确 OPIC cash 未来只能作为 `opic_cash_bucket_as_additive_priority_feature`，需要 manual strategy descriptor weight，且 `opic_cash_never_overrides_topic_suppression_or_host_budget`。
- `runtime_mapping.current_sources` 是 `topic_link_edges`、`topic_link_observations`、`frontier_attempts`、`topic_frontier_states` 和 `frontier_ready_queue`；current gaps 是 `opic_cash_not_persisted`、`outlink_cash_delta_not_materialized`、`priority_formula_does_not_include_opic_cash` 和 `no_adaptive_opic_window_runtime`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_opic_scoring_filter`、`not_cash_propagation_job`、`not_priority_mutation`、`not_full_link_matrix_store`、`not_pagerank_batch_job`、`not_frontier_claim`、`not_crawler_execution`、`not_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `outlink_lists_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 OPIC research note。
- 测试：`test_frontier_opic_cash_capacity_plan_sizes_compact_online_importance_state`、`test_url_opic_cash_capacity_plan_returns_compact_capacity_diagnostic`、`test_url_opic_cash_capacity_plan_rejects_invalid_request`、route mount 和 documentation baseline 覆盖。

### 12.86z 第三主线补强：generated content near-duplicate index capacity plan（迭代 85z）

承接 generated crawler 的 `saved_information_summary`、SimHash near-duplicate storage skip advisory、learning backlog、promotion readiness 和 saved-field coverage plan，本轮对照 datasketch MinHash LSH、text-dedup MinHash+LSH pipeline 和 DataTrove large-scale text deduplication，把“只保存有用信息且避免重复保存模板/轻微改写正文”的 future signature index 先落成只读 capacity / contract plan。关键边界是：当前不实现 runtime MinHash index，不执行 LSH query，不做 storage-skip decision，不删除 payload，不训练模型，不创建 repair job，不执行 crawler，也不自动晋升脚本。

- 新增 `docs/external-project-research/datasketch/README.md`、`docs/external-project-research/text-dedup/README.md` 和 `docs/external-project-research/datatrove/README.md`，记录 MinHash signature、LSH bucket、candidate pair、large-scale text dedup pipeline 和 WebArchiver compact evidence 边界。
- 新增 `GeneratedScriptRunService.content_near_duplicate_index_plan()` 和 HTTP `GET /api/generated-scripts/content-near-duplicate-index-plan?expected_saved_record_count=1000000000&retained_signature_window_count=4&minhash_permutation_count=128&minhash_hash_bytes=8&average_signature_metadata_bytes=128&lsh_band_count=32&average_lsh_bucket_entry_bytes=48&candidate_pair_rate=0.08&average_candidate_pair_row_bytes=96&shard_count=4096&target_lsh_entries_per_shard=50000000`。
- profile 为 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1`，`dedupe_model=compact_minhash_lsh_saved_content_signature_index`，`external_references` 包含 `datasketch_minhash_lsh`、`text_dedup_minhash_lsh` 和 `datatrove_large_scale_text_deduplication`。
- plan 估算 `estimated_signature_row_count`、`estimated_signature_bytes`、`estimated_lsh_bucket_entry_count`、`estimated_lsh_bucket_bytes`、`estimated_candidate_pair_count`、candidate pair bytes、total GiB/TiB、per-shard signature rows、LSH entries、candidate pairs、bytes 和 `index_pressure`。
- 默认十亿 saved records、4 个 retained signature windows、128 permutation、32 LSH bands、4096 shards 下，估算 4,000,000,000 signature rows、128,000,000,000 LSH bucket entries、320,000,000 candidate pairs、约 9.807 TiB total index footprint，per shard 约 31,250,000 LSH entries，`index_pressure.status=bounded`。
- `signature_row_shape`、`lsh_bucket_entry_shape` 和 `candidate_pair_row_shape` 只保存 site/window/band/hash key、record identity digest、MinHash signature bytes、useful text digest prefix、script/spec、template/field/quality/language/length buckets 和 candidate-pair bucket；不保存 raw URL、raw text、raw field value 或 raw script source。
- `dedupe_boundaries.signature_source=saved_information_summary_useful_text_digest_and_readability_signal`，`index_strategy=minhash_lsh_candidate_generation_before_manual_storage_policy_activation`，`review_sink=generated_learning_backlog_and_promotion_readiness_profile`，`storage_skip_policy=manual_strategy_descriptor_required_before_runtime_skip`，`template_noise_policy=near_duplicate_evidence_never_replaces_schema_validation_or_topic_relevance`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_exact_content_hash`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 datasketch / text-dedup / DataTrove research notes。
- 测试：`test_generated_crawler_content_near_duplicate_index_plan_sizes_compact_lsh_signature_index`、`test_generated_crawler_content_near_duplicate_index_plan_rejects_invalid_inputs`、`test_generated_crawler_content_near_duplicate_index_plan_route_delegates_inputs`、`test_generated_crawler_content_near_duplicate_index_plan_route_rejects_invalid_inputs`、route mount 和 documentation baseline 覆盖。

### 12.86za 第三主线补强：generated content near-duplicate signature readiness profile（迭代 85za）

承接 MinHash LSH capacity plan，本轮把“是否已经具备写 signature index 的 compact evidence”落成 recent-run profile。它仍不写 runtime MinHash index、不做 LSH query、不跳过保存、不删除 payload、不训练模型、不执行爬虫、不自动晋升脚本。

- 新增 `GeneratedScriptRunService.content_near_duplicate_signature_profile()` 和 HTTP `GET /api/generated-scripts/content-near-duplicate-signature-profile?limit=20`。
- profile 为 `datasketch-inspired-generated-content-near-duplicate-signature-profile-v1`，`source=generated_script_runs.saved_information_summary_near_duplicate_evidence`。
- profile 从 recent `saved_information_summary` 读取 useful text digest、unique digest、readability signal、low-noise readable rate、saved-information hit rate、near-duplicate fingerprint / candidate / cluster counts，输出 `signature_ready_run_count`、`signature_readiness_counts`、digest uniqueness rate 和 bounded `run_profiles`。
- `signature_index_policy.reference=datasketch_minhash_lsh_saved_useful_text_signatures`，并声明 LSH 只做 candidate generation，storage-skip 必须有 manual strategy。
- 每个 run profile 只保留 run/script id、acceptance status、signature readiness status、signature pressure score、digest/readability/saved-information rates、near-duplicate counts 和 recommended index action；不返回 raw URL、raw text、raw field value 或 script source。
- recommended action 只作为 review/learning evidence：`collect_signature_evidence`、`improve_saved_information_capture`、`tighten_save_policy_template_noise`、`prepare_manual_lsh_storage_skip_review` 或 `eligible_for_lsh_signature_index`。
- 测试：`test_generated_crawler_content_near_duplicate_signature_profile_reports_readiness_without_raw_text` 和 `test_generated_crawler_content_near_duplicate_signature_profile_route_uses_bounded_limit`。

### 12.87z 第一主线补强：bounded TimeMap cursor paging（迭代 86z）

### 12.86zb 第三主线补强：generated content near-duplicate index feed readiness profile（迭代 85zb）

承接 datasketch MinHash LSH、text-dedup MinHash+LSH 和 DataTrove large-scale text deduplication，本轮把 recent-run signature readiness 与 future MinHash/LSH index capacity plan 之间补上只读 feed readiness profile。它仍不写 runtime MinHash index、不做 LSH query、不跳过保存、不删除 payload、不训练模型、不执行爬虫、不自动晋升脚本。

- 新增 `GeneratedScriptRunService.content_near_duplicate_index_feed_readiness_profile()` 和 HTTP `GET /api/generated-scripts/content-near-duplicate-index-feed-readiness-profile?limit=20`。
- profile 为 `datatrove-text-dedup-inspired-generated-content-near-duplicate-index-feed-readiness-profile-v1`，`source=generated_script_runs.saved_information_summary_for_near_duplicate_index_feed`。
- profile 从 recent generated run summaries 的 `saved_information_summary` 读取 useful text digest、readability signal、saved-information hit rate、near-duplicate advisory 和 acceptance metadata，输出 `index_feed_ready_run_count`、`signature_row_candidate_count`、`lsh_bucket_entry_candidate_count`、`manual_review_candidate_count`、`index_feed_readiness` 和 bounded `feed_row_profiles`。
- 每个 feed row 只保留 run/script id、acceptance status、index-feed readiness status、`partition_key=script_id_mod_1024_plus_recent_signature_window`、signature / LSH candidate counts、candidate-pair review count、near-duplicate cluster count、useful-text uniqueness rate、readability / saved-information rates 和 recommended feed action；不返回 raw URL、raw text、raw field value 或 script source。
- `index_feed_contract` 连接 `datasketch-inspired-generated-content-near-duplicate-signature-profile-v1` 和 `datasketch-text-dedup-inspired-generated-content-near-duplicate-index-plan-v1`，并声明 candidate generation only、manual storage policy gate 和 32-band LSH assumption。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_feed_row_profiles`、`not_runtime_minhash_index`、`not_runtime_lsh_query`、`not_index_writer`、`not_storage_skip_decision`、`not_payload_delete_decision`、`not_training_job`、`not_repair_job_creation`、`not_crawler_execution`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`raw_script_source_not_returned`、`raw_prompts_not_returned` 和 `raw_completions_not_returned`。
- 测试：`test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_bridges_signature_evidence_without_raw_text`、`test_generated_crawler_content_near_duplicate_index_feed_readiness_profile_route_uses_bounded_limit`、route mount 和 documentation baseline 覆盖。

承接 Memento TimeMap、pywb CDXJ 表示和 OutbackCDX URL-key/time lookup，本轮把 `/api/replay/timemap` 从“返回当前 URL 的全部 memento 列表”补强为 runtime-safe bounded page。关键边界是：当前仍不是全局 CDX server、WARC byte locator 或 access-control decision；它只返回 replay memento metadata，不返回 raw URL persistence evidence 或 payload bytes。

- `GET /api/replay/timemap?url=...&limit=1000&cursor=...` 新增 bounded pagination。`limit` 默认 1000，硬上限 5000，非法值返回 `limit must be between 1 and 5000`；cursor 形状为 `timestamp:capture_kind:capture_id`，例如 `20260511090000:get:7`。
- `replay_urlkey_index_timemap_entries()` 现在接受 `after=(timestamp, capture_kind, capture_id)`，在 `replay_urlkey_capture_index` 上按 `timestamp ASC, capture_kind ASC, capture_id ASC` 做 keyset cursor 过滤，仍用 `urlkey_hash_prefix + urlkey` 限定 original URL。
- JSON TimeMap 新增 `page` 对象，包含 `limit`、`returned_count`、`has_more`、`next_cursor`、`index_source`、`cursor`、`raw_url_persisted=false` 和 `payload_bytes_returned=false`。
- `index_source` 对 TimeMap 明确为 `replay_urlkey_capture_index` 或 `capture_table_scan_fallback`。当 cursor 已经超过持久索引末尾但该 URL 仍有索引行时，响应保持 `replay_urlkey_capture_index`，不会切换到 fallback source。
- fallback 路径也改为 bounded current lookup：GET/POST capture 表按 `coalesce(finished_at, started_at)` 做 DB-side cursor 过滤和 per-table limit，再按 `timestamp, capture_kind, capture_id` 合并排序；它只作为索引缺失时的兼容路径，不是十亿级主路径。
- limitations 新增并文档化 `bounded_timemap_page`、`cursor_uses_urlkey_timestamp_capture_id` 和 `not_full_timemap_when_has_more`，并继续保留 `not_global_cdx_server`、`not_access_control_decision`、`raw_url_not_returned` 和 `payload_bytes_not_returned`。
- link-format、CDXJ 和 NDJSON TimeMap 使用同一 bounded page，但暂不在 body/header 中暴露 page metadata；JSON 是 operator/client 获取 `next_cursor` 的权威表示。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、Memento、pywb、OutbackCDX 和 OpenWayback research notes。
- 测试：`test_replay_timemap_paginates_persisted_urlkey_index_without_capture_scan`、`test_replay_timemap_empty_indexed_page_after_cursor_does_not_fall_back`、`test_replay_timemap_fallback_applies_cursor_and_limit`、`test_fallback_timemap_records_apply_cursor_before_limit_across_capture_tables`、`test_replay_timemap_rejects_invalid_limit_and_cursor` 和 `test_replay_urlkey_index_timemap_entries_apply_keyset_cursor`。

### 12.88z 第二主线补强：ready queue claim pressure profile（迭代 87z）

承接 pgmq / Graphile Worker 的 `SKIP LOCKED` queue lessons、worker-bound ready queue claim、topic-aware global claim order 和 stale-row reconciliation，本轮补充 Solid Queue 调研，并把“是否可以把 bounded scan 收敛为单行 dequeue”先落成只读压力诊断。关键边界是：当前不改变 claim-next 语义，不引入 Solid Queue / pgmq 依赖，不使用 row lock，不创建 lease / attempt，也不 mutate `frontier_ready_queue`。

- 新增 `docs/external-project-research/solid-queue/README.md`，记录 Solid Queue database-backed Active Job backend、`FOR UPDATE SKIP LOCKED`、delayed / recurring / concurrency / queue priority control、深队列 polling 风险和 WebArchiver 的适配边界。
- 新增 `FrontierRunner.frontier_ready_queue_claim_pressure_profile()` 和 HTTP `GET /api/frontier/ready-queue/claim-pressure-profile?limit=100&shard_id=7&worker_id=worker-a&worker_lease_generation=4`。
- profile 为 `solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1`，沿用 claim-next 的 `claim_order_policy`、ready-row filter、worker owned shard filter 和 `limit + 1` bounded sample。
- 每个 sampled candidate 会重新读取当前 URL/domain/frontier state，并检查 worker lease、domain policy、future `next_eligible_at`、frontier suppression / terminal status、host budget policy 和 host budget capacity，分类为 `claimable`、`blocked` 或 `stale`。
- 响应包含 `claimability_counts`、`reason_counts`、bounded `candidate_profiles` 和 `single_row_dequeue_readiness.profile=solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1`。
- `single_row_dequeue_readiness` 暴露 `top_candidate_claimable`、`claimable_within_sample`、`first_claimable_position`、`would_single_row_dequeue_stall_on_top_candidate` 和 `bounded_scan_required_to_find_first_claimable`，用于判断如果下一步改成 pgmq / Solid Queue 风格单行 dequeue，top stale / blocked row 是否会让 worker 空转。
- limitations 明确 `read_only_pressure_profile`、`bounded_ready_rows_only`、`not_live_claim`、`not_row_lock`、`not_queue_mutation`、`not_single_sql_dequeue_update` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index、pgmq 和 Graphile Worker research notes。
- 测试：`test_frontier_ready_queue_claim_pressure_profile_classifies_candidate_scan_pressure_without_mutation`、`test_frontier_ready_queue_claim_pressure_profile_reports_host_budget_capacity_pressure`、`test_frontier_ready_queue_claim_pressure_profile_route_delegates_to_runner`、route mount 和 documentation baseline 覆盖。

### 12.88z.1 第二主线补强：ready queue single SQL claim plan（迭代 87z.1）

承接 pgmq `read()` 的 single SQL claim 形态和上一轮 claim-pressure-profile，本轮新增只读 migration contract，用于在改动 live `claim-next` 前估算 visibility timeout claim state、确认必须保留的 worker/host/topic/idempotency 边界。

- 新增 `FrontierRunner.frontier_ready_queue_single_sql_claim_plan()` 和 HTTP `GET /api/frontier/ready-queue/single-sql-claim-plan`。
- profile 为 `pgmq-inspired-ready-queue-single-sql-claim-plan-v1`，claim model 为 `select_for_update_skip_locked_plus_update_returning_visibility_timeout`。
- plan 按 `expected_ready_row_count`、`expected_claims_per_second`、`visibility_timeout_seconds`、`average_claim_row_bytes`、`shard_count` 和 `worker_count` 估算 ready rows per shard、claims/sec per shard/worker、`estimated_in_flight_visibility_row_count` 和 `estimated_claim_state_gibibytes`。
- `single_sql_claim_contract.reference_model=pgmq_read_select_for_update_skip_locked_update_vt_returning`，candidate selection 必须保持 `claim_order_policy`，mutation 是 same-statement ready row claim + visibility timeout update，returning shape 包含 ready queue id、URL/state/domain/shard ids、lease/attempt ids 和 `claim_expires_at`。
- migration requirements 明确 `add_or_reuse_claim_expires_at_visibility_column`、`single_statement_candidate_lock_and_claim_update`、`stale_projection_rejection_before_attempt_creation`、`host_budget_capacity_check_before_returning_claim`、`idempotent_result_commit_key_remains_frontier_lease_attempt_url` 和 `manual_rollout_after_claim_pressure_profile_is_healthy`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_pgmq_extension_install`、`not_single_sql_claim_runtime`、`not_ready_queue_migration`、`not_visibility_timeout_column_migration`、`not_background_reclaim_scheduler`、`not_claim_order_change`、`not_frontier_claim`、`not_crawler_execution`、`not_exactly_once_commit`、`raw_urls_not_returned` 和 `raw_worker_identity_not_returned`。
- 测试：`test_frontier_ready_queue_single_sql_claim_plan_sizes_pgmq_style_visibility_claim`、`test_frontier_ready_queue_single_sql_claim_plan_rejects_invalid_inputs`、`test_frontier_ready_queue_single_sql_claim_plan_route_delegates_to_runner` 和 `test_frontier_ready_queue_single_sql_claim_plan_route_rejects_invalid_request`。

### 12.89z 第三主线补强：generated crawler usefulness pressure profile（迭代 88z）

承接 generated crawler 的 `saved_information_summary`、saved-information scorecard、quality improvement profile 和 near-duplicate index plan，本轮对照 LangExtract source-grounded structured extraction 与 Unstructured useful-content partitioning，把“为什么 AI 生成爬虫保存了模板化/低价值/未可靠 grounding 内容”的 run-level evidence 落成只读 compact pressure profile。关键边界是：当前不保存 source span，不保存 raw text / raw field value / raw URL / raw script source，不执行 storage-skip，不训练模型，不创建 repair job，不执行 crawler，也不自动晋升脚本。

- 新增 `docs/external-project-research/langextract/README.md`，记录 source grounding、example/schema guided extraction、long-document chunking / multipass extraction 和 WebArchiver compact evidence 边界。
- 新增 `GeneratedScriptRunService.usefulness_pressure_profile()` 和 HTTP `GET /api/generated-scripts/usefulness-pressure-profile?limit=20`。
- profile 为 `langextract-unstructured-inspired-generated-usefulness-pressure-profile-v1`，`source=generated_script_runs.saved_information_summary_and_validation_evidence`。
- profile 从 `saved_information_summary` 读取 saved-information hit rate、low-noise readable rate、template noise max、useful text uniqueness、near-duplicate advisory candidate / cluster counts、failed quality metric count、failed schema field count、provenance failure count 和 confidence failure count。
- `pressure_signals` 包含 `field_grounding_gap`、`template_noise_pressure`、`saved_information_gap`、`near_duplicate_pressure` 和 `low_useful_text_diversity`；`pressure_signal_counts` 与 `pressure_run_count` 用于 operator 快速判断当前失败形状。
- recommended action 优先级为 `add_or_repair_field_grounding`、`tighten_save_policy_template_noise`、`improve_saved_information_capture`、`tighten_near_duplicate_storage_skip_policy`、`review_useful_text_diversity`，否则 `monitor`；`recommended_action_counts` 汇总每类 action 的 run count。
- `run_profiles` 是 bounded preview，并暴露 `run_profile_limit`、`run_profile_count`、`run_profile_total_count` 和 `run_profile_truncated`；每个 item 只包含 run/script id、acceptance status、`pressure_score`、低基数 signals/action 和 compact rates/counts。
- `usefulness_policy.grounding_reference=langextract_source_grounded_extractions`，阈值包含 `minimum_saved_information_hit_rate=0.8`、`minimum_low_noise_readable_rate=0.5`、`minimum_useful_text_uniqueness_rate=0.75` 和 `low_noise_template_noise_ratio_max=0.25`，并声明 `raw_text_persisted=false`、`raw_field_values_returned=false`。
- limitations 明确 `compact_profile_only`、`recent_runs_only`、`bounded_run_profiles`、`not_raw_text_store`、`not_source_span_store`、`not_storage_skip_decision`、`not_training_job`、`not_auto_script_promotion`、`raw_urls_not_returned`、`raw_field_values_not_returned` 和 `raw_script_source_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 LangExtract research note。
- 测试：`test_generated_crawler_usefulness_pressure_profile_ranks_compact_repair_signals`、`test_generated_crawler_usefulness_pressure_profile_route_uses_bounded_limit`、`test_generated_run_scorecards_report_input_run_limit_and_truncation`、route mount 和 documentation baseline 覆盖。

### 12.90z 第一主线补强：PREMIS preservation event log capacity plan（迭代 89z）

承接 payload fixity sample plan、LOCKSS-inspired preservation replica quorum plan 和 OCFL-inspired artifact lifecycle plan，本轮对照 Archivematica PREMIS metadata 与 Library of Congress PREMIS standard，把长期保存动作的 object/event/agent/rights evidence 先落成只读 append-only ledger capacity / contract plan。关键边界是：当前不写 runtime event ledger，不创建 full PREMIS store，不生成 METS，不做 format registry、rights management、payload fixity verification、repair execution 或 access-control decision。

- 新增 `docs/external-project-research/archivematica/README.md`，记录 Archivematica 的 PREMIS event / agent metadata、PREMIS-in-METS AIP evidence，以及 WebArchiver 不把完整 PREMIS/METS 模型塞进 hot capture tables 的边界。
- 新增 `capture_preservation_event_log_capacity_plan()` 和 HTTP `GET /api/captures/preservation-event-log-capacity-plan?expected_preserved_object_count=1000000000&average_events_per_object_per_year=12&retention_years=10&average_event_row_bytes=192&agent_count=128&average_agent_row_bytes=160&event_type_count=16&average_event_type_row_bytes=96&hot_partition_days=30&shard_count=1024`。
- profile 为 `premis-archivematica-inspired-preservation-event-log-capacity-plan-v1`，`event_log_model=append_only_compact_preservation_event_ledger`。
- plan 估算 `estimated_annual_event_count`、`estimated_retained_event_count`、annual / retained event log bytes、`daily_event_window`、hot partition pressure、`event_type_registry` bytes、`agent_registry` bytes、per-shard retained events 和 per-shard event log bytes。
- `premis_entity_mapping` 映射 `premis_object_event_agent_rights` 的 object、event、agent 和 rights 概念；`preservation_event_boundaries.implementation_reference=archivematica_premis_event_agent_metadata`。
- `event_row_shape` 只保存 preservation event id、event day、object digest prefix、object identifier digest、event type/datetime/outcome/detail bucket、linking agent/object identifier、capture/artifact id、payload digest prefix 和 object size bucket；sharding 使用 `event_day_plus_object_digest_prefix`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_event_writer`、`not_full_premis_store`、`not_mets_writer`、`not_format_registry`、`not_rights_management_system`、`not_payload_fixity_verifier`、`not_repair_execution`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_returned`、`artifact_paths_not_returned`、`raw_event_detail_not_returned` 和 `operator_identity_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 Archivematica research note。
- 测试：`test_capture_preservation_event_log_capacity_plan_sizes_premis_event_ledger`、`test_capture_preservation_event_log_capacity_plan_rejects_invalid_inputs`、`test_preservation_event_log_capacity_plan_route_returns_capacity_descriptor`、`test_preservation_event_log_capacity_plan_route_rejects_invalid_inputs`、route mount 和 documentation baseline 覆盖。

### 12.91z 第二主线补强：ready queue worker commit profile（迭代 90z）

承接 worker-bound ready queue claim、worker tick、Temporal-style `frontier_result_commit` 和 `frontier_result_commits` unique ledger，本轮对照 Sidekiq at-least-once retry / idempotent job guidance，把“worker 是否真的带 claim evidence、terminal attempt 是否真的带幂等 commit evidence”落成只读 operator profile。关键边界是：当前不新增表、不改变 claim-next 语义、不 claim ready row、不 tick worker、不续约 lease、不写 result commit，也不声明 exactly-once worker runtime。

- 新增 `docs/external-project-research/sidekiq/README.md`，记录 Sidekiq small job args、at-least-once retry、idempotent and transactional job side effect、reliability / retry boundary，以及 WebArchiver 不引入 Sidekiq / Redis runtime 的适配边界。
- 新增 `FrontierRunner.frontier_ready_queue_worker_commit_profile()` 和 HTTP `GET /api/frontier/ready-queue/worker-commit-profile?limit=100&attempt_limit=100&shard_id=7`。
- profile 为 `sidekiq-temporal-inspired-frontier-worker-commit-profile-v1`，source 为 `frontier_ready_queue_and_frontier_attempts`。
- ready-row sample 只读取当前 claimed `frontier_ready_queue` rows，按 `limit + 1` 判断 `claimed_ready_row_sample_truncated`；`worker_claim_coverage` 汇总 `worker_claim_evidence`、claim payload、`frontier_lease_id`、`frontier_attempt_id`、non-claimed claim status 和 `worker_lease_policy_required`。
- terminal-attempt sample 只读取最近 terminal `frontier_attempts`，按 `attempt_limit + 1` 判断 `terminal_attempt_sample_truncated`；`result_commit_coverage` 汇总 `frontier_result_commit` evidence、commit key、`ledger_status`、`frontier_result_commits` ledger row、attempt status counts 和 ledger status counts。
- `idempotency_contract.reference_model=sidekiq_at_least_once_idempotent_jobs`，并记录 `current_commit_evidence=frontier_result_commit`、`ledger_table=frontier_result_commits`、`unique_constraint=uq_frontier_result_commits_commit_key`、`commit_key_scope=frontier_lease_attempt_url`、`worker_claim_source=frontier_worker_leases` 和 `retry_policy=late_or_duplicate_worker_results_must_reuse_commit_key`。
- terminal attempt profile 只返回 `commit_key_digest_prefix`，不返回 raw commit key；ready row profile 不返回 raw worker identity；整体不返回 raw URL 或 payload bytes。
- limitations 明确 `read_only_profile`、`bounded_claimed_ready_rows_only`、`bounded_recent_terminal_attempts_only`、`not_live_claim`、`not_worker_tick`、`not_lease_renewal`、`not_result_commit_writer`、`not_exactly_once_commit`、`raw_urls_not_returned`、`raw_worker_identity_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 Sidekiq research note。
- 测试：`test_frontier_ready_queue_worker_commit_profile_summarizes_worker_claim_and_commit_coverage`、`test_frontier_ready_queue_worker_commit_profile_rejects_invalid_inputs`、`test_frontier_ready_queue_worker_commit_profile_route_delegates_to_runner`、route mount 和 documentation baseline 覆盖。

### 12.92z 第一主线补强：artifact object lock readiness profile（迭代 91z）

承接 content-addressed artifact storage、immutable write policy audit、missing/reference profiles、paged deletion plan 和 approval ledger，本轮对照 AWS S3 Object Lock 与 MinIO Object Retention，把“后端是否声明 object lock 能力、应用侧删除门禁是否齐备”落成只读 readiness profile。关键边界是：当前不配置 object lock、不验证 WORM、不写 legal hold、不执行 retention policy、不读 payload、不扫描 storage inventory、不返回 raw URL 或 artifact path，也不执行删除。

- 新增 `docs/external-project-research/s3-object-lock/README.md`，记录 S3 Object Lock / MinIO Object Retention 的 retention period、legal hold、governance mode、compliance mode 和 WORM vocabulary，以及 WebArchiver 只做 metadata-only readiness evidence 的边界。
- 新增 `artifact_storage_object_lock_readiness_profile()` 和 HTTP `GET /api/captures/artifact-storage-object-lock-readiness-profile?limit=50`。
- profile 为 `s3-object-lock-inspired-artifact-retention-readiness-profile-v1`，source 为 `artifact_storage_backend_capability_and_active_references`。
- `backend_retention_capabilities` 复用 backend capability profile 的 `retention` 字段，尤其是 `object_lock_supported`；`readiness.backend_object_lock_status` 会把 true/false 映射为 `supported` / `unsupported`，把 `provider-dependent` 或 unknown 映射为 `unknown`。
- `application_retention_controls` 汇总 `content-addressed-artifact-immutable-write-policy-audit-v1`、`content-addressed-artifact-deletion-plan-v1`、`content-addressed-artifact-deletion-plan-page-v1`、`content-addressed-artifact-deletion-approval-v1`、`content-addressed-artifact-deletion-approval-status-v1`、`minimum_age_seconds` 和 `blocked_retention_keys`。
- `object_lock_contract.reference_model=s3_object_lock_retention_legal_hold`，`retention_modes=[governance, compliance]`，`legal_hold=supported_when_backend_reports_object_lock`，`application_delete_gate_source=artifact_storage_deletion_plan_and_approval_status`。
- `reference_coverage` 只复制 active reference count、pending response reference count、bytes、distinct storage key count、multi-reference key count 和 top-list boundary count；它不返回 `top_referenced_keys`，避免泄露 artifact paths。
- limitations 明确 `read_only_profile`、`metadata_only`、`payload_bytes_not_read`、`not_object_lock_configuration`、`not_object_lock_verification`、`not_legal_hold_writer`、`not_retention_policy_enforcement`、`not_delete_execution`、`not_storage_inventory_reader`、`not_payload_fixity_verification`、`raw_urls_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 S3 Object Lock research note。
- 测试：`test_artifact_storage_object_lock_readiness_profile_reports_backend_and_application_delete_gates`、`test_artifact_storage_object_lock_readiness_profile_marks_unknown_backend_capability`、`test_artifact_storage_object_lock_readiness_profile_rejects_invalid_limit_without_querying`、`test_artifact_storage_object_lock_readiness_profile_route_delegates_to_lifecycle_service`、`test_artifact_storage_object_lock_readiness_profile_route_maps_invalid_input_to_400`、route mount 和 documentation baseline 覆盖。

### 12.92aa 第一主线补强：artifact object lock verification profile（迭代 91aa）

承接 object-lock readiness profile，本轮把“后端声明能力”推进到 bounded 对象级 retention / legal-hold metadata 验证。关键边界是：当前只读当前版本 metadata，不配置 bucket，不写 legal hold，不执行 retention policy，不读取 payload，不返回 raw URL / artifact path / 完整 storage key，也不是 version-aware WORM compliance proof 或 delete executor。

- 新增 `artifact_storage_object_lock_verification_profile()`、HTTP `GET /api/captures/artifact-storage-object-lock-verification-profile?prefix=get-artifacts/&limit=100` 和 CLI `storage-audit --object-lock-verification-profile`。
- S3 backend 新增 `object_lock_metadata()`，通过 `get_object_retention` / `get_object_legal_hold` 读取 retention mode、retain-until date 和 legal-hold status；local backend 返回 unsupported compact evidence。
- profile 为 `s3-object-lock-inspired-artifact-retention-verification-profile-v1`，输出 `checked_storage_key_count`、`checked_storage_key_truncated`、`object_lock_covered_key_count`、`object_lock_missing_key_count`、`verification_status_counts`、`retention_mode_counts`、`legal_hold_status_counts` 和 bounded `sample_rows`。
- `sample_rows` 只返回 `storage_key_hash_prefix`、reference count、content length bucket、verification/object-lock status、retention mode、legal-hold status 和低基数 error kind，不返回 raw URL、payload bytes、artifact path 或完整 storage key。
- limitations 明确 `bounded_object_lock_verification`、`current_version_only`、`not_object_lock_configuration`、`not_legal_hold_writer`、`not_retention_policy_enforcement`、`not_delete_execution`、`not_payload_fixity_verification`、`payload_bytes_not_read`、`raw_urls_not_returned`、`artifact_paths_not_returned` 和 `not_exactly_once_worker_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_artifact_storage_object_lock_verification_profile_checks_bounded_object_metadata_without_paths`、`test_artifact_storage_object_lock_verification_profile_marks_unsupported_backend`、`test_artifact_storage_object_lock_verification_profile_rejects_invalid_limit_without_querying`、`test_artifact_storage_object_lock_verification_profile_route_delegates_to_lifecycle_service`、`test_main_storage_audit_object_lock_verification_profile_prints_report_and_closes_session` 和 documentation baseline 覆盖。

### 12.92ab 第一主线补强：artifact inventory manifest compact run ledger（迭代 91ab）

承接 single inventory manifest reader，本轮把一次性 manifest join profile 推进到 compact run ledger。关键边界是：当前仍只处理单个 JSONL/CSV manifest，不做跨 manifest consistent snapshot，不生成 delete manifest，不执行 repair/delete，不读取 payload，不保存 raw inventory keys / raw URL / artifact path，也不是 exactly-once worker runtime。

- 新增迁移 0053 和 ORM `ArtifactStorageInventoryManifestRun` / `artifact_storage_inventory_manifest_runs`。
- 表字段保存 `manifest_run_key`、`run_id`、worker、`inventory_cursor`、manifest key hash / prefix、prefix hash prefix、manifest format、complete flag、ingest status、manifest bytes / row scan / object / reference / orphan / missing counts 和 compact summary JSON。
- 新增 `record_artifact_storage_inventory_manifest_run()`，先调用 `artifact_storage_inventory_manifest_profile()` 读取单 manifest，再写 `s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-record-v1`。
- 新增 CLI `artifact-storage-inventory-manifest-record --manifest-key inventory/daily.jsonl --manifest-format jsonl --complete-manifest --worker-id ...` 和 HTTP `POST /api/captures/artifact-storage-inventory-manifest-record`。
- ledger policy 明确 `manifest_key_stored_as_hash=true`、`raw_inventory_keys_stored=false`、`payload_bytes_stored=false`、`cursor_persisted=true` 和 `cross_manifest_consistent_snapshot=false`。
- limitations 明确 `single_manifest_ledger_record`、`bounded_inventory_manifest_reader`、`cursor_persisted_for_manifest_sequence_only`、`not_cross_manifest_consistent_snapshot`、`not_inventory_ledger_reconciler`、`not_delete_execution`、`not_repair_execution`、`not_object_lock_verification`、`raw_inventory_keys_not_stored` 和 `not_exactly_once_worker_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_record_artifact_storage_inventory_manifest_run_writes_compact_ledger_without_raw_keys`、`test_parser_includes_artifact_storage_inventory_manifest_record_command`、`test_main_artifact_storage_inventory_manifest_record_prints_summary`、`test_artifact_storage_inventory_manifest_record_route_writes_compact_ledger`、`test_artifact_storage_inventory_manifest_run_table_columns_and_indexes`、`test_artifact_storage_inventory_manifest_run_migration_metadata` 和 documentation baseline 覆盖。

### 12.93z 第二主线补强：adaptive refetch status profile（迭代 92z）

承接 refetch due-window capacity plan、`FrontierStrategyDescriptor.refetch_policy`、`topic_frontier_states.next_eligible_at`、retry/revisit 等待状态和当前 content signature evidence，本轮对照 Apache Nutch `FetchSchedule` / `AdaptiveFetchSchedule` 与 Apache StormCrawler status stream / next fetch date vocabulary，把“当前 frontier 里有哪些 retry/revisit/queued row 已 due、仍等待、是否有可支持自适应 refetch 的 evidence”落成只读 bounded operator profile。关键边界是：它不是 capacity plan，不执行完整 due-window scan，不实现 AdaptiveFetchSchedule runtime，不消费或突变 ready queue，不做 HTTP 304 / ETag / Last-Modified validator，不检测 content signature changed / not-modified，不 claim worker，也不返回 raw URL 或 payload。

- 更新 `docs/external-project-research/apache-nutch/README.md` 和 `docs/external-project-research/apache-stormcrawler/README.md`，并在 external research index 标记 Nutch / StormCrawler 的 adaptive refetch status profile 落地。
- 新增 `FrontierRunner.frontier_adaptive_refetch_status_profile()` 和 HTTP `GET /api/frontier/adaptive-refetch-status-profile?limit=1000`。
- profile 为 `nutch-stormcrawler-inspired-frontier-adaptive-refetch-status-profile-v1`，source 为 `topic_frontier_states_refetch_metadata`，`adaptive_refetch_policy.reference_model=nutch_adaptive_fetchschedule_and_stormcrawler_next_fetch_date`。
- 当前 due 字段是 `topic_frontier_states.next_eligible_at`，fallback due 字段是 `topic_frontier_states.retry_after` 和 `topic_frontier_states.revisit_after`，content-change signal 是 `topic_frontier_states.last_content_signature`，interval policy source 是 `FrontierStrategyDescriptor.refetch_policy`，status stream field 是 `crawl_status`。
- profile 使用 `limit + 1` 只读采样最近 `topic_frontier_states`，输出 `sample_limit`、`sampled_state_count`、`sample_truncated`、`status_counts`、`due_now_count`、`waiting_count`、`retry_waiting_count`、`revisit_waiting_count`、`stale_due_count`、`due_reason_counts`、`waiting_reason_counts`、`overdue_bucket_counts`、`future_wait_bucket_counts`、`revisit_hint_counts` 和 `adaptive_refetch_evidence`。
- `adaptive_refetch_evidence` 汇总 `last_content_signature_count`、`interval_evidence_count`、`selected_count_total`、`success_count_total` 和 `failure_count_total`；这些只说明当前状态表已有 refetch evidence 覆盖，不等于已经实现 changed / not-modified adaptive interval adjustment。
- limitations 明确 `read_only_profile`、`bounded_recent_frontier_states_only`、`not_full_due_window_scan`、`not_adaptive_fetchschedule_runtime`、`not_status_stream_runtime`、`not_ready_queue_mutation`、`not_http_validator`、`not_content_change_detector`、`not_frontier_claim`、`not_worker_lease`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index、Apache Nutch 和 Apache StormCrawler research notes。
- 测试：`test_frontier_adaptive_refetch_status_profile_summarizes_bounded_due_state_without_urls`、`test_frontier_adaptive_refetch_status_profile_rejects_invalid_limit_without_querying`、`test_frontier_adaptive_refetch_status_profile_route_delegates_to_runner`、`test_frontier_adaptive_refetch_status_profile_route_rejects_invalid_limit`、route mount 和 documentation baseline 覆盖。

### 12.94z 第三主线补强：generated automation retry-backoff profile（迭代 93z）

承接 generated crawler automation request ledger 的 completion outcome、improvement priority、repair advisory、dead-letter review 和 manual requeue，本轮对照 Apache Airflow deferrable operators / retry exponential backoff，以及 Argo Workflows `retryStrategy` / backoff vocabulary，把 failed request 的 retry readiness 先落成只读 profile。关键边界是：当前不 retry、不 requeue、不 claim request、不创建 worker lease、不执行 crawler、不启动 schedule daemon、不创建 Airflow DAG 或 Argo Workflow，也不返回 raw request payload、raw URL、raw worker identity、脚本源码或 claim token hash。

- 新增 `docs/external-project-research/apache-airflow/README.md`，记录 deferrable operator 等待不占 worker slot、retry delay / exponential backoff vocabulary，以及 WebArchiver 不引入 Airflow DAG runtime 的边界。
- 新增 `docs/external-project-research/argo-workflows/README.md`，记录 `retryStrategy`、retry limit、retry policy 和 backoff vocabulary，以及 WebArchiver 不创建 Argo Workflow 的边界。
- 新增 `GeneratedScriptRunService.generated_crawler_automation_request_retry_backoff_profile()` 和 HTTP `GET /api/generated-scripts/automation-requests/retry-backoff-profile?limit=20&max_retry_count=3&initial_backoff_seconds=300&max_backoff_seconds=3600`。
- profile 为 `airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1`，source 为 `generated_crawler_automation_requests`。
- `retry_policy.reference_model=airflow_retry_exponential_backoff_and_argo_retry_strategy`，字段包含 `max_retry_count`、`initial_backoff_seconds`、`max_backoff_seconds`、retryable/manual-review failure reason hints 和 `computed_from_fields`。
- profile 只读取 `request_status=failed` 的 bounded failed sample；可选 `automation_kind=schedule|sensor|repair` 会在 sample 前过滤 worker queue kind。
- 输出 `retry_status_counts`、`automation_kind_counts`、`failure_reason_counts`、`retry_ready_count`、`retry_waiting_count`、`retry_exhausted_count`、`manual_review_required_count`、`backoff_bucket_counts` 和 bounded `retry_candidate_profiles`。
- status 分类为 `retry_ready`、`retry_waiting`、`retry_exhausted` 和 `manual_review_required`；schema / validation / quality / max-stalled 类 failure 优先进入 manual review。
- `retry_candidate_profiles` 只保留 request/run/script ids、automation metadata、completion status、failure reason、claim count、backoff seconds、retry ready time、retry after seconds、retry status 和 retry action。
- limitations 明确 `read_only_retry_backoff_profile`、`bounded_failed_sample`、`not_full_ledger_scan`、`not_retry_operation`、`not_requeue_operation`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_airflow_dag`、`not_argo_workflow`、`not_auto_script_promotion`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index、Apache Airflow 和 Argo Workflows research notes。
- 测试：`test_generated_crawler_automation_request_retry_backoff_profile_classifies_failed_requests_without_payloads`、`test_generated_crawler_automation_request_retry_backoff_profile_filters_by_automation_kind`、`test_generated_crawler_automation_request_retry_backoff_profile_rejects_invalid_policy_without_querying`、`test_generated_crawler_automation_request_retry_backoff_profile_route_delegates_policy`、`test_generated_crawler_automation_request_retry_backoff_profile_route_rejects_invalid_kind_before_service`、`test_generated_crawler_automation_request_retry_backoff_profile_route_maps_invalid_policy_to_400`、route mount 和 documentation baseline 覆盖。

### 12.95z 第三主线补强：generated automation policy-checked retry requeue（迭代 94z）

承接 retry-backoff profile 和 broad manual requeue，本轮对照 Celery task ack/redelivery、idempotent task、`max_retries`、`retry_backoff` 与 jitter vocabulary，把 failed request 的“可重试并重新入 pending”落成显式 policy-checked mutation。关键边界是：它不是 background retry worker、bulk redrive、claim endpoint、worker lease、workflow runtime、schedule daemon 或 crawler executor；它只在 operator 显式请求且 retry policy 判断为 `retry_ready` 时修改一行。

- 新增 `docs/external-project-research/celery/README.md`，记录 Celery worker redelivery、idempotency、manual retry、autoretry、backoff 和 jitter 对 WebArchiver 的启发。
- 新增 `GeneratedScriptRunService.retry_requeue_failed_generated_crawler_automation_request()` 和 HTTP `POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue`。
- 响应 profile 为 `celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-v1`，source 为 `generated_crawler_automation_requests`。
- 请求体必须包含 reviewer，可选 `max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`；`retry_policy.reference_model=celery_airflow_argo_retry_backoff_policy`。
- service 对目标 row 使用 row lock，只允许 `request_status=failed` 且 retry-backoff classification 为 `retry_ready` 的 row 变回 `pending`。
- `retry_waiting`、`retry_exhausted` 和 `manual_review_required` 返回 `retry_requeue_result=not_retry_ready`，不 commit、不 mutation。
- 成功时清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`completed_at`、`completion_status` 和 `completion_json`，但保留 `claim_count`，返回 `preserved_claim_count` 和 `reset_claim_count=false`。
- 持久 `claim_json` 写入 `celery-airflow-argo-inspired-generated-crawler-automation-request-retry-requeue-metadata-v1`、compact previous completion metadata、retry policy、retry candidate profile 和 `requeue_action=policy_checked_failed_to_pending_retry`，不复制 `request_json`、raw URL、raw worker identity、脚本源码或 claim token hash。
- limitations 明确 `policy_checked_retry_requeue_only`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 Celery research note。
- 测试：`test_retry_requeue_failed_generated_crawler_automation_request_requeues_ready_without_resetting_claim_count`、`test_retry_requeue_failed_generated_crawler_automation_request_refuses_waiting_and_review_rows_without_mutation`、`test_retry_requeue_failed_generated_crawler_automation_request_rejects_invalid_policy_without_querying`、`test_retry_requeue_failed_generated_crawler_automation_request_route_delegates_policy`、`test_retry_requeue_failed_generated_crawler_automation_request_route_rejects_blank_reviewer_before_service`、`test_retry_requeue_failed_generated_crawler_automation_request_route_maps_invalid_policy_to_400`、route mount 和 documentation baseline 覆盖。

### 12.95aa 第三主线补强：generated automation bounded retry-ready requeue（迭代 95aa）

承接 single-row retry gate，本轮对照 RQ Job Registries / FailedJobRegistry、Sidekiq retry/dead-set operator vocabulary 和 Celery retry policy，把 failed request registry 的“小批量 policy-ready requeue”落成 bounded mutation。关键边界是：它不是 retry all、background retry worker、bulk redrive、worker claim、worker lease、workflow runtime、schedule daemon 或 crawler executor；它只扫描 bounded failed sample，并且只把 retry policy 判断为 `retry_ready` 的 rows 改回 pending。

- 新增 `docs/external-project-research/rq/README.md`，记录 RQ Job Registries / FailedJobRegistry 对 generated crawler failed request view 的启发。
- 扩展 `docs/external-project-research/celery/README.md` 和 `docs/external-project-research/sidekiq/README.md`，把 retry requeue ready batch 与 retry policy / retry-set vocabulary 对齐。
- 新增 `GeneratedScriptRunService.retry_requeue_ready_generated_crawler_automation_requests()` 和 HTTP `POST /api/generated-scripts/automation-requests/retry-requeue-ready`。
- 响应 profile 为 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-v1`，source 为 `generated_crawler_automation_requests`。
- 请求体必须包含 reviewer，可选 `limit`、`automation_kind`、`max_retry_count`、`initial_backoff_seconds` 和 `max_backoff_seconds`；`retry_policy.reference_model=celery_airflow_argo_retry_backoff_policy`。
- service 按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 做 bounded failed scan，使用 row lock / `SKIP LOCKED`，并返回 `skip_locked_failed_scan` limitation。
- 只有 `retry_status=retry_ready` 的 rows 变回 `pending`；`retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 进入 compact `refused_request_profiles`，不 mutation。
- 成功 rows 清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`completed_at`、`completion_status` 和 `completion_json`，但保留 `claim_count`，并写入 `rq-sidekiq-celery-inspired-generated-crawler-automation-request-retry-requeue-ready-metadata-v1`。
- 响应返回 `sampled_failed_request_count`、`retry_requeue_ready_truncated`、`retry_requeued_count`、`skipped_request_count`、`retry_status_counts`、`requeued_requests` 和 `refused_request_profiles`，不复制 `request_json`、raw URL、raw worker identity、脚本源码或 claim token hash。
- limitations 明确 `bounded_retry_requeue_ready`、`skip_locked_failed_scan`、`failed_request_only`、`retry_ready_only`、`claim_count_preserved`、`not_background_retry_worker`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index、RQ、Sidekiq 和 Celery research notes。
- 测试：`test_retry_requeue_ready_generated_crawler_automation_requests_requeues_only_ready_rows`、`test_retry_requeue_ready_generated_crawler_automation_requests_filters_kind_and_commits_only_when_mutated`、`test_retry_requeue_ready_generated_crawler_automation_requests_rejects_invalid_policy_without_querying`、`test_retry_requeue_ready_generated_crawler_automation_requests_route_delegates_policy`、`test_retry_requeue_ready_generated_crawler_automation_requests_route_rejects_invalid_input_before_service`、`test_retry_requeue_ready_generated_crawler_automation_requests_route_maps_invalid_policy_to_400`、route mount 和 documentation baseline 覆盖。

### 12.95aa.1 第三主线补强：generated automation bounded dead-letter requeue（迭代 95aa.1）

承接 dead-letter review、stale reclaim max-stalled evidence 和 retry-ready batch gate，本轮对照 RQ FailedJobRegistry、Sidekiq dead set 和 BullMQ failed set，把 dead-letter rows 的小批量 redrive 落成显式 operator mutation。关键边界是：它不是 retry all、background redrive worker、bulk worker claim、worker lease、workflow runtime、schedule daemon 或 crawler executor；它只扫描 bounded failed sample，并且只把带 dead-letter completion metadata 的 rows 改回 pending。

- 新增 `GeneratedScriptRunService.requeue_dead_letter_generated_crawler_automation_requests()` 和 HTTP `POST /api/generated-scripts/automation-requests/dead-letter-requeue`。
- 响应 profile 为 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-v1`，source 为 `generated_crawler_automation_requests`。
- 请求体必须包含 reviewer，可选 `limit` 和 `automation_kind`。
- service 按 `request_status=failed`、可选 `automation_kind=schedule|sensor|repair`、`completed_at` / `id` 做 bounded failed scan，使用 row lock / `SKIP LOCKED`，并返回 `skip_locked_failed_scan` limitation。
- 只有 completion profile 为 `temporal-sqs-bullmq-inspired-generated-crawler-automation-request-dead-letter-metadata-v1` 的 rows 变回 `pending`；其他 failed rows 进入 compact `skipped_request_profiles`，不 mutation。
- 成功 rows 清空 `claimed_by_worker`、`claimed_at`、`claim_expires_at`、`claim_token_hash`、`claim_token_hash_prefix`、`completed_at`、`completion_status` 和 `completion_json`，并重置 `claim_count=0`。
- 成功 rows 写入 `rq-sidekiq-bullmq-inspired-generated-crawler-automation-request-dead-letter-requeue-metadata-v1`、compact previous completion metadata、`requeue_action=dead_letter_failed_to_pending`、`claim_count_reset=true` 和 `launch_crawler=false`。
- 响应返回 `sampled_failed_request_count`、`dead_letter_requeue_truncated`、`dead_letter_requeued_count`、`skipped_request_count`、`previous_claim_count_total`、`completion_profile_counts`、`requeued_requests` 和 `skipped_request_profiles`，不复制 `request_json`、raw URL、raw worker identity、脚本源码或 claim token hash。
- limitations 明确 `bounded_dead_letter_requeue`、`skip_locked_failed_scan`、`dead_letter_metadata_required`、`failed_request_only`、`claim_count_reset`、`not_background_redrive_task`、`not_bulk_redrive`、`not_request_claim`、`not_worker_lease`、`not_crawler_execution`、`not_schedule_daemon`、`not_workflow_runtime`、`not_cursor_advancement`、`request_json_not_returned`、`raw_urls_not_returned`、`raw_worker_identity_not_returned`、`raw_script_source_not_returned` 和 `claim_token_hash_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、RQ、Sidekiq 和 BullMQ research notes。
- 测试：`test_requeue_dead_letter_generated_crawler_automation_requests_requeues_only_dead_letters`、`test_requeue_dead_letter_generated_crawler_automation_requests_filters_kind_and_commits_only_when_mutated`、`test_requeue_dead_letter_generated_crawler_automation_requests_rejects_invalid_input_without_querying`、`test_requeue_dead_letter_generated_crawler_automation_requests_route_delegates_reviewer_limit_and_kind`、`test_requeue_dead_letter_generated_crawler_automation_requests_route_rejects_invalid_input`、`test_requeue_dead_letter_generated_crawler_automation_requests_route_maps_service_value_error`、route mount 和 documentation baseline 覆盖。

### 12.95ab 第二主线补强：frontier ranking feedback readiness profile（迭代 95ab）

承接 Open Bandit Pipeline / Vowpal Wabbit 的 logged feedback contract 和 Apache Solr LTR 的 feature-store readiness，本轮对照 Metarank ranking event / interaction event / click-through join 边界，把 frontier ranking feedback 的“是否已经能离线 join”落成只读 profile。关键边界是：当前不创建 Metarank runtime、不创建 feedback join job、不训练 ranker、不做 counterfactual policy evaluation、不自动激活 strategy，也不返回 raw URL、raw page text 或 raw branch scope key。

- 新增 `docs/external-project-research/metarank/README.md`，记录 `/feedback` 的 item/user/interaction/ranking event、`/rank` request id feedback join、click-through training 和 feature/model/state/train/source 配置边界。
- 新增 `TopicLearningService.frontier_ranking_feedback_readiness_profile()` 和 HTTP `GET /api/topic-review/frontier-ranking-feedback-readiness-profile?limit=500`。
- 响应 profile 为 `metarank-inspired-frontier-ranking-feedback-readiness-profile-v1`，source 为 `frontier_decision_audits_frontier_attempts_topic_labels_branch_yield_metrics`。
- service 从 bounded recent `frontier_decision_audits`、`frontier_attempts`、`topic_page_labels` 和 `branch_yield_metrics` 汇总 ranking event、interaction/reward evidence 和 URL-id join readiness。
- `sample` 输出 `ranking_event_count`、`ranking_event_with_action_probability_count`、`ranking_event_with_strategy_version_count`、`selected_url_id_count`、`terminal_attempt_count`、`attempt_result_event_count`、`topic_label_event_count` 和 `branch_yield_metric_count`。
- `join_readiness` 输出 `decision_to_attempt_join_ready_count`、`decision_to_label_join_ready_count`、`reward_signal_event_count`、`readiness_status`、`blockers`、`selected_url_id_missing`、`action_probability_coverage_rate`、`decision_to_attempt_join_coverage_rate` 和 `decision_to_label_join_coverage_rate`。
- `readiness_status` 只会是 `ready_for_offline_feedback_join` 或 `needs_more_feedback_evidence`；blockers 包含 `action_probability_missing`、`selected_url_id_missing` 和 `reward_signal_missing`。
- `event_stream_contract` 明确 `ranking_event=frontier_decision_audits`、`interaction_event=frontier_attempts + topic_page_labels`、`item_event=topic_frontier_states/url_id metadata (not read here)`、`reward_join_key=selected_url_id/url_id` 和 `action_probability_required=true`。
- `metarank_boundaries` 明确 `feature_events=compact_topic_feature_log`、`feedback_join=bounded_readiness_profile_only` 和 `ranker_training=not_runtime_ranker_training`。
- limitations 明确 `compact_profile_only`、`bounded_recent_decisions_only`、`bounded_recent_attempts_only`、`bounded_recent_labels_only`、`bounded_branch_yield_metrics_only`、`not_runtime_ranker`、`not_feedback_join_job`、`not_model_training`、`not_counterfactual_policy_evaluation`、`not_automatic_strategy_activation`、`raw_urls_not_returned`、`raw_page_text_not_returned` 和 `raw_branch_scope_keys_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md`、external research index 和 Metarank research note。
- 测试：`test_frontier_ranking_feedback_readiness_profile_summarizes_event_join_readiness_without_raw_urls`、`test_frontier_ranking_feedback_readiness_profile_rejects_invalid_limit`、`test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_returns_profile`、`test_topic_review_frontier_ranking_feedback_readiness_profile_endpoint_rejects_invalid_limit`、route mount 和 documentation baseline 覆盖。

### 12.95ac 主线一补强：archive proxy capture plan（迭代 95ac）

承接 warcprox / Brozzler 的 browser traffic proxy capture 边界，本轮把 live browser network WARC capture 做成只读容量和契约计划。关键边界是：当前不启动 warcprox、不运行 proxy daemon、不发网络请求、不抓 browser traffic、不写 WARC/WACZ，也不改变现有 artifact-first export；它只把 browser driver 与 WARC writer 的解耦边界、metadata row shape 和 rollout requirements 固化为可测试 API。

- 新增 `capture_archive_proxy_capture_plan()` 和 HTTP `GET /api/captures/archive-proxy-capture-plan`。
- 响应 profile 为 `warcprox-inspired-archive-proxy-capture-plan-v1`，source 为 `application.capture_manifest.capture_archive_proxy_capture_plan`。
- `capture_model=browser_driver_network_via_archive_proxy_warc_writer`，默认按 10 亿 browser captures、每次 80 个 network exchanges、16 KiB HTTP record、192 bytes proxy metadata row、1 GiB WARC segment 和 4096 shards 估算。
- 输出 `estimated_proxy_exchange_count`、`estimated_warc_payload_pebibytes`、`estimated_proxy_metadata_tebibytes`、`estimated_warc_segment_count` 和 per-shard proxy metadata / WARC segment pressure。
- `archive_proxy_capture_contract.reference_model=warcprox_browser_traffic_proxy_warc_writer`，明确 browser action driver 不序列化 WARC，proxy writer 负责 `warcinfo` / `request` / `response` / `revisit` records、digest policy 和 resource graph summary。
- `proxy_metadata_row_shape` 只保存 WARC segment locator、payload digest prefix、content length/type/status/dependency buckets，`raw_url_persisted=false` 且 `payload_bytes_persisted_in_metadata=false`。
- `migration_requirements` 包含 `manual_archive_proxy_capability_flag`、`attempt_result_archive_proxy_capture_evidence`、`proxy_writer_profile_and_warc_segment_locator`、`proxy_resource_graph_summary_for_replay_dependency_qa`、`payload_digest_index_feed_from_proxy_records` 和 `manual_rollout_after_artifact_export_parity_is_verified`。
- `current_runtime_mapping.archive_proxy=not_configured`，当前 WARC source 仍是 `persisted_capture_artifacts`。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_warcprox_runtime`、`not_proxy_daemon`、`not_browser_capture_runtime`、`not_network_request`、`not_warc_writer`、`not_wacz_builder`、`not_runtime_deduplication_store`、`not_payload_byte_compare`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 warcprox research note。
- 测试：`test_capture_archive_proxy_capture_plan_sizes_warcprox_style_browser_traffic_capture`、`test_capture_archive_proxy_capture_plan_rejects_invalid_inputs`、`test_archive_proxy_capture_plan_route_returns_capacity_descriptor`、`test_archive_proxy_capture_plan_route_rejects_invalid_inputs` 和 documentation baseline 覆盖。

### 12.95ad 主线一补强：payload chunk dedupe capacity plan（迭代 95ad）

承接 Restic 的 content-defined chunking + ~16 MiB pack file 路线（详见新增 `docs/external-project-research/restic/`），把 WARC-revisit 之外的 *局部 chunk-level dedupe* 边界做成只读容量计划。WARC-revisit 只识别整响应 digest 相等的去重；模板/广告/局部变更场景下，两份 95% 相同的响应仍会被完整保存。CDC + pack file 是把这部分潜在 10× 存储节省做成 metadata-only 边界的最低门槛。

- 新增 `capture_payload_chunk_dedupe_capacity_plan()` 和 HTTP `GET /api/captures/payload-chunk-dedupe-capacity-plan`。
- 响应 profile 为 `restic-inspired-payload-chunk-dedupe-capacity-plan-v1`，source 为 `application.capture_manifest.capture_payload_chunk_dedupe_capacity_plan`。
- `dedup_model=content_defined_chunking_above_per_response_revisit_dedupe`，默认按 1000 亿 payload objects、每个 64 KiB、`revisit_skip_rate=0.70`、512 KiB 平均 chunk、`chunk_dedup_ratio=0.30`、16 MiB pack file、4 KiB pack header 和 1024 shards 估算。
- 输出 `baseline_payload_pebibytes`、`revisit_skipped_pebibytes`、`post_revisit_payload_pebibytes`、`chunk_layer`（chunker / 平均 chunk / chunk_count / distinct_chunk_count / chunk_dedup_ratio / chunk_dedupe_bytes_saved / chunk_id_algorithm=sha256_content_addressed）、`chunk_index`（row_count / row_bytes / row_shape）、`pack_files`（pack_file_bytes / pack_file_count / pack_header_overhead）、`estimated_net_storage_pebibytes_saved` 和 per-shard chunk / pack file pressure。
- `chunk_index.row_shape` 只保存 `chunk_digest_prefix`、`content_length`、`pack_file_id`、`pack_offset`、`pack_length`、`codec_level`，`raw_url_persisted=false`、`payload_persisted=false`、`artifact_path_persisted=false`。
- `complement_with` 明确叠加顺序：`warc_revisit_records=per_response_payload_digest_dedupe_runs_first`、`zstd_dictionary=applied_per_chunk_or_per_pack_after_chunk_dedupe`、`object_store_backend=pack_file_is_the_actual_put_unit_for_s3_seaweedfs_ozone`。
- limitations 明确 `capacity_plan_only`、`not_runtime_chunker`、`not_rabin_fingerprint_runtime`、`not_warc_writer`、`not_wacz_builder`、`not_payload_recompression_job`、`not_pack_file_writer`、`not_chunk_index_writer`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read`、`artifact_paths_not_returned`、`not_replacement_for_warc_revisit_records` 和 `not_replacement_for_payload_digest_index`。
- 文档同步 `docs/external-project-research/restic/README.md`、`docs/external-project-research/README.md`（主线 1 索引追加 `restic/` 条目和 2026-05-23 dated additions 摘要）。
- 测试：`test_capture_payload_chunk_dedupe_capacity_plan_estimates_savings_above_warc_revisit`、`test_capture_payload_chunk_dedupe_capacity_plan_rejects_invalid_inputs`、`test_payload_chunk_dedupe_capacity_plan_route_returns_capacity_descriptor`、`test_payload_chunk_dedupe_capacity_plan_route_rejects_invalid_inputs` 和 `test_capture_routes_exist` 增补 `payload_chunk_dedupe_capacity_plan` 覆盖。

### 12.95ae 主线一 + 主线二补强：capture tier readiness plan（迭代 95ae）

承接 ClueWeb22 的 10B 文档 B/A/L tier 模型（详见新增 `docs/external-project-research/clueweb22/`），把"哪些 capture 应该升级到富证据 tier"的边界做成只读容量计划。在 10^11 capture 量级，全员升级到 tier-L（screenshot + render visual feature）会把存储成本提升一个数量级；按主题命中 / host budget / route package 主动请求来 *按需升级* 才是正确路径。

- 新增 `capture_tier_readiness_plan()` 和 HTTP `GET /api/captures/tier-readiness-plan`。
- 响应 profile 为 `clueweb22-inspired-capture-tier-readiness-plan-v1`，source 为 `application.capture_manifest.capture_tier_readiness_plan`。
- `tier_model=additive_tier_b_a_l_evidence_per_capture`，默认按 1000 亿 captures、tier-B 每 capture 8 KiB（metadata + readable_text preview + structured link summary）、tier-A 每 capture 增量 32 KiB（DOM + structured fields + link graph row）、tier-L 每 capture 增量 512 KiB（screenshot + render visual feature + model-annotated summary）、`tier_a_promotion_rate=0.02`、`tier_l_promotion_rate=0.001` 和 1024 shards 估算。
- tier-A 的 `promotion_gate=frontier_topic_hit_or_route_package_request_or_generated_script_request`；tier-L 的 `promotion_gate=high_topic_hit_and_host_budget_allows_and_runtime_capability_grants_render`。
- 输出 `tier_b` / `tier_a` / `tier_l`（各 tier_label / 默认状态 / bytes_per_capture / expected_count / total_bytes / total_pebibytes / evidence_kinds / promotion_gate）、`total_storage_pebibytes`、`baseline_uniform_tier_l_total_pebibytes`（假设全员升级到 L 时的存储）和 `estimated_storage_pebibytes_saved`。
- `tier_promotion_policy` 明确：`additive=higher_tier_never_replaces_lower_tier_evidence`、`warc_raw_response_anchor=tier_b_does_not_remove_warc_raw_response_evidence`、`dynamic_promotion_signals=[frontier_topic_hit_score_bucket, host_budget_allows_additional_render, route_package_or_generated_script_requests_dom_or_screenshot, runtime_capability_policy_grants_browser_render]`、`demotion_policy=no_runtime_tier_demotion_without_capture_manifest_governance`。
- `complement_with` 明确叠加位置：`warc_revisit_records=tier_b_count_falls_when_revisit_dedupe_marks_revisit_records`、`payload_chunk_dedupe=applied_to_response_bodies_before_tier_evidence_promotion`、`extraction_schema=tier_a_structured_field_rows_carry_typed_extraction_schema_lineage`。
- limitations 明确 `capacity_plan_only`、`not_runtime_tier_promotion`、`not_screenshot_renderer`、`not_dom_extractor`、`not_link_graph_builder`、`not_capture_manifest_writer`、`not_replacement_for_capture_manifest`、`not_warc_writer`、`not_wacz_builder`、`not_access_control_decision`、`raw_urls_not_returned`、`payload_bytes_not_read`、`artifact_paths_not_returned`。
- 文档同步 `docs/external-project-research/clueweb22/README.md`、`docs/external-project-research/README.md`（主线 1 索引追加 `clueweb22/` 条目和 2026-05-23 dated additions 摘要）。
- 测试：`test_capture_tier_readiness_plan_estimates_additive_tier_b_a_l_storage_and_savings`、`test_capture_tier_readiness_plan_rejects_invalid_inputs`、`test_tier_readiness_plan_route_returns_capacity_descriptor`、`test_tier_readiness_plan_route_rejects_invalid_inputs` 和 `test_capture_routes_exist` 增补 `tier_readiness_plan` 覆盖。

### 12.95af 主线二补强：topic link graph compression capacity plan（迭代 95af）

承接 `webgraph/` 和 `common-crawl-webgraphs/` 外部研究，把 10^9 URL / 10^11 arc 量级下 `topic_link_edges` 的存储成本做成只读容量计划。WebGraph 公开论文显示 BV-succinct 压缩可以把每条 arc 从 64 字节降到 ~4 bit，差距是 ~128 倍；varint+delta 中间层把 hot ORM path 之外的离线 arc 流降到 ~6 bytes/arc。本计划把三层共存的边界固定下来。

- 新增 `topic_link_graph_compression_capacity_plan()` 和 HTTP `GET /api/topic-review/topic-link-graph-compression-capacity-plan`。
- 响应 profile 为 `webgraph-inspired-topic-link-graph-compression-capacity-plan-v1`，source 为 `graph.topic_link_edges.topic_link_graph_compression_capacity_plan`。
- `compression_model=naive_row_versus_varint_delta_arc_stream_versus_webgraph_bv`，默认按 10 亿 URL、1000 亿 arc、64 bytes naive row、6 bytes varint arc、4 bits webgraph arc、16 bytes vertex index row 和 1024 shards 估算。
- 输出 `naive_representation` / `varint_delta_arc_stream` / `webgraph_bv_succinct` / `vertex_index` 四层 size，加 `average_out_degree` 和 per-tier `estimated_savings_rate_vs_naive` / `estimated_savings_pebibytes_vs_naive`。
- `compression_layer_contract` 明确每层运行时边界：`naive_for=current_orm_row_in_postgres_with_runtime_topic_score_lookups`、`varint_delta_for=offline_arc_stream_export_and_keyset_paged_arc_replay`、`webgraph_bv_for=very_long_term_cold_compressed_arc_archive_only_offline_graph_analytics`、`vertex_index_for=random_access_lookup_by_source_url_id_into_arc_stream_or_bv_file`、`live_frontier_runtime_uses=naive_orm_rows_or_precomputed_compact_features`。
- `complement_with` 明确与既有 `webgraph-inspired-topic-link-arc-stream-v1`、`graphx-inspired-topic-link-graph-feature-snapshot-v1`、`commoncrawl-inspired-topic-link-host-domain-feature-profile-v1` 的分层关系。
- limitations 明确 `capacity_plan_only`、`not_runtime_compressor`、`not_webgraph_runtime`、`not_bv_encoder`、`not_pagerank`、`not_connected_components`、`not_live_frontier_ranking`、`not_arc_stream_writer`、`not_vertex_index_writer`、`raw_urls_not_returned`、`raw_arcs_not_returned`。
- 测试：`test_topic_link_graph_compression_capacity_plan_estimates_naive_varint_and_webgraph`、`test_topic_link_graph_compression_capacity_plan_rejects_invalid_inputs`、`test_topic_review_topic_link_graph_compression_capacity_plan_returns_capacity_descriptor`、`test_topic_review_topic_link_graph_compression_capacity_plan_rejects_invalid_inputs` 覆盖。

### 12.95ag 主线三补强：generated saved-information yield capacity plan（迭代 95ag）

直接回应用户主线三目标："AI 针对网站生成爬虫脚本，只保存有用信息而不重复保存网页模板框架等无用信息"。把"AI 抽取 vs. 全 readable_text 基线"的存储差距和必要的 fallback / template signature / saved_record_index 边界做成只读容量计划，承接 `extruct/`、`trafilatura/`、`diffbot/`、`langextract/` 等外部研究的 typed-field + provenance 思路。

- 新增 `GeneratedScriptRunService.saved_information_yield_plan()` 和 HTTP `GET /api/generated-scripts/saved-information-yield-plan`。
- 响应 profile 为 `extruct-trafilatura-inspired-generated-saved-information-yield-plan-v1`，source 为 `generated_script_runs.saved_information_yield_plan`。
- `yield_model=ai_per_site_script_saves_typed_useful_fields_plus_template_signature_versus_full_readable_text_baseline`，默认按 1000 亿 captures、3 KiB readable_text baseline、512 B AI extraction、`ai_script_coverage_rate=0.6`、10 000 active scripts、2 KiB per-script template signature、96 B saved_record_index row 和 1024 shards 估算。
- 输出 `baseline`（全 readable_text）、`ai_extraction`（按 coverage 切分 AI 与 fallback 两段）、`template_signature`（stored_once_per_script=True）、`saved_record_index`（row_count、row_shape、`raw_url_persisted=false`、`payload_persisted=false`）、`ai_pipeline_total_pebibytes`、`estimated_storage_pebibytes_saved`、`estimated_savings_rate_vs_baseline` 和 sharding。
- `saved_record_acceptance_contract` 明确：`ai_extraction_does_not_remove_warc_raw_response_evidence=true`、AI 抽取不会替换 search index 消费的 readable_text、template signature 只用于 template-only 页面 detection skip 而不是 storage skip、AI script 被拒或低置信时 fallback 回 readable_text baseline。
- `complement_with` 明确与 `tier_readiness_plan`、`near_duplicate_index_plan`、`payload_chunk_dedupe_capacity_plan` 的分层关系（AI extraction 节省的是 derived extracted storage，不影响 raw WARC payload）。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_extractor`、`not_template_signature_trainer`、`not_storage_skip_decision`、`not_warc_writer`、`not_search_index_writer`、`not_replacement_for_warc_raw_response`、`not_replacement_for_readable_text_extraction`、`not_field_provenance_validator`、`not_script_promotion_decision`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_saved_information_yield_plan_estimates_storage_saved_by_ai_extraction`、`test_generated_saved_information_yield_plan_rejects_invalid_inputs`、`test_generated_crawler_saved_information_yield_plan_route_delegates_inputs`、`test_generated_crawler_saved_information_yield_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95ah 主线三补强：generated extraction schema migration plan（迭代 95ah）

承接 12.95ag 的 saved-information yield plan，进一步把"AI 重新生成抽取脚本之后，老 schema 的 saved_records 如何保留 / 何时重抽 / 是否可回滚"的边界做成只读容量计划。这是 AI 持续改进 + 法律审计 + 搜索索引一致性三者之间的硬约束。

- 新增 `GeneratedScriptRunService.extraction_schema_migration_plan()` 和 HTTP `GET /api/generated-scripts/extraction-schema-migration-plan`。
- 响应 profile 为 `airbyte-singer-inspired-generated-extraction-schema-migration-plan-v1`，source 为 `generated_script_runs.extraction_schema_migration_plan`。
- `migration_model=version_tagged_saved_records_with_reviewer_approved_re_extraction_from_raw_warc`，默认按 10 000 scripts × 3 schema versions × 1 000 000 saved_records per version（即 3 ×10^10 saved_records）、1 KiB 重抽 cost、192 B lineage row、`migrated_records_rate=0.6` 和 1024 shards 估算。
- 输出 `expected_script_count`、`average_schema_versions_per_script`、`total_schema_version_count`、`saved_records`（total / under_latest / under_prior / re_extracted / awaiting_migration / migrated_records_rate）、`schema_lineage`（row shape 包含 `parent_extraction_schema_version`、`migration_status`、`reviewer_id`、`approval_timestamp`、`deprecated_at`）、`migration_re_extraction`（compute_pebibytes、`source_evidence=raw_warc_response_or_capture_artifact`、`no_runtime_re_extraction_on_search_request=true`）、`migration_contract` 和 sharding。
- `migration_contract` 明确：`saved_records_under_prior_versions_preserved_for_audit=true`、`search_index_version_tagged_per_saved_record=true`、`rollback_to_prior_schema_version_supported=true`、`rollback_keeps_re_extracted_records_under_their_own_version=true`、`no_destructive_overwrite_of_prior_records=true`、`reviewer_required_for_promotion_and_rollback=true`。
- `complement_with` 明确与 `saved_information_yield_plan`（同 schema 版本内的 per-capture yield）、`tier_readiness_plan`（tier-A row 携带 schema lineage）、`near_duplicate_index_plan`（near_duplicate dedupe 仅在同一 schema 版本内）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_re_extractor`、`not_runtime_warc_reader`、`not_search_reindexer`、`not_script_promotion_decision`、`not_script_rollback_decision`、`not_schema_lineage_writer`、`not_replacement_for_capture_manifest`、`not_replacement_for_warc_raw_response`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_schema_definitions_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_extraction_schema_migration_plan_sizes_version_tagged_records_and_lineage`、`test_generated_extraction_schema_migration_plan_rejects_invalid_inputs`、`test_generated_crawler_extraction_schema_migration_plan_route_delegates_inputs`、`test_generated_crawler_extraction_schema_migration_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95ai 主线一补强：capture derived corpus capacity plan（迭代 95ai）

承接 `common-crawl/` 外部研究，把 Common Crawl 的 WARC + WAT + WET 分层 corpus 思路映射为 WebArchiver 在 10^11 capture 量级下的"选择性 WAT/WET 衍生层 + on-demand 重生成"边界。WAT 平均 8 KiB/capture，WET 平均 4 KiB/capture；如果给每个 capture 都生成等于无谓增加 ~1500 PiB。本计划把选择性覆盖率 + 重生成 contract 固定为只读容量计划，不再增加任何 runtime 生成路径。

- 新增 `capture_derived_corpus_capacity_plan()` 和 HTTP `GET /api/captures/derived-corpus-capacity-plan`。
- 响应 profile 为 `common-crawl-inspired-capture-derived-corpus-capacity-plan-v1`，source 为 `application.capture_manifest.capture_derived_corpus_capacity_plan`。
- `derived_corpus_model=selective_wat_wet_derived_layer_above_raw_warc_with_on_demand_regeneration`，默认按 1000 亿 captures、8 KiB WAT、4 KiB WET、`derived_corpus_coverage_rate=0.05`、64 B index row、`expected_on_demand_regeneration_rate=0.01` 和 1024 shards 估算。
- 输出 `baseline_uniform_full_coverage`（WAT/WET 全量基线）、`selective_coverage`（按 coverage 切分 WAT/WET 总量 + `promotion_gate=tier_a_or_tier_l_capture_or_topic_review_or_search_corpus_request`）、`derived_corpus_index`（row_shape 包含 `wat_artifact_key_prefix`、`wet_artifact_key_prefix`、`generator_version`，`raw_url_persisted=false`、`raw_text_persisted=false`、`artifact_path_persisted=false`）、`on_demand_regeneration`（regeneration_capture_count / compute_bytes，`source_evidence=raw_warc_response_record`、`trigger=external_corpus_consumer_request_or_replay_qa_request`、`no_runtime_regeneration_on_search_request=true`）和 `estimated_storage_pebibytes_saved`。
- `derived_corpus_contract` 明确：`raw_warc_remains_primary_anchor_evidence=true`、`wat_wet_are_regeneratable_derivatives=true`、`wat_wet_never_replace_raw_warc=true`、`deleting_wat_wet_is_not_a_capture_lifecycle_event=true`、`selective_coverage_governed_by_tier_readiness_or_corpus_request=true`。
- `complement_with` 明确与 `tier_readiness_plan`（覆盖 tier-A/L promotion gates）、`warc_revisit_records`（revisit 跳过重新计算 WAT/WET）、`payload_chunk_dedupe_capacity_plan`（CDC 作用于 raw WARC payload 而非 WAT/WET 文本层）、`saved_information_yield_plan`（AI typed fields 是独立层）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_wat_generator`、`not_runtime_wet_generator`、`not_runtime_warc_reader`、`not_replacement_for_raw_warc`、`not_replacement_for_readable_text_extraction`、`not_replacement_for_capture_manifest`、`not_search_index_writer`、`not_corpus_export_writer`、`raw_urls_not_returned`、`raw_text_not_returned`、`raw_field_values_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_capture_derived_corpus_capacity_plan_estimates_selective_wat_wet_with_on_demand_regen`、`test_capture_derived_corpus_capacity_plan_rejects_invalid_inputs`、`test_derived_corpus_capacity_plan_route_returns_capacity_descriptor`、`test_derived_corpus_capacity_plan_route_rejects_invalid_inputs` 和 `test_capture_routes_exist` 增补 `derived_corpus_capacity_plan` 覆盖。

### 12.95aj 主线二补强：topic velocity adaptive recrawl plan（迭代 95aj）

直接回应用户主线二目标的最后一句："最后可以进化成对网站的爬虫(比如定期搜索爬取改网站中我需要的主题信息)"。承接 `ache/` focused crawler 与 `crawl4ai/` 的 topic-driven crawl 思路，把"按主题活跃度选择 recrawl 间隔"做成只读容量计划，与已有 content-change-based AdaptiveFetchSchedule（12.93z）正交叠加。

- 新增 `frontier_topic_velocity_recrawl_plan()` 和 HTTP `GET /api/frontier/topic-velocity-recrawl-plan`。
- 响应 profile 为 `ache-crawl4ai-inspired-frontier-topic-velocity-recrawl-plan-v1`，source 为 `scheduler.url_identity.frontier_topic_velocity_recrawl_plan`。
- `recrawl_model=site_topic_pair_velocity_band_selects_recrawl_interval`，默认按 10 000 000 site-topic pairs、168h 观察窗、`high_band_fraction=0.05`、`medium=0.20`、`low=0.50`（stale 由 1 - 三者推出，默认 0.25）、间隔 1h/6h/24h/168h、128B decision row、64B velocity_history row 和 1024 shards 估算。
- 输出 per-band（fraction / count / interval / events_per_day / selection_signal）、`total_recrawl_events_per_day`、`decision_log`（row_shape 包含 `selected_band`、`next_recrawl_at`、`topic_velocity_signal_bucket`、`decision_day`、`policy_version`，`raw_url_persisted=false`、`raw_topic_text_persisted=false`）、`velocity_history`（row_shape 包含 `topic_match_count_in_window`、`current_band`、`observation_window_seconds`）和 sharding。
- `topic_velocity_contract` 明确：`additive_to_content_change_adaptive_refetch=true`、`band_chosen_per_site_topic_pair_not_per_url=true`、`band_change_does_not_recrawl_immediately_only_changes_next_interval=true`、`host_budget_and_robots_policy_still_apply=true`、`reviewer_can_pin_band_for_audit=true`。
- `complement_with` 明确与 `frontier_refetch_due_window_plan`（per-URL content-change adaptive refetch 保持正交）、`saved_information_yield_plan`（high band pairs 产生更多 AI extracted records）、`tier_readiness_plan`（high band pairs 更可能触发 tier-A/L promotion）、`topic_link_graph_compression_capacity_plan`（topic velocity band 可离线聚合为 per-site_topic authority signal）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_band_selector`、`not_runtime_recrawl_executor`、`not_velocity_history_writer`、`not_decision_log_writer`、`not_topic_frontier_state_mutation`、`not_replacement_for_content_change_adaptive_refetch`、`not_host_budget_decision`、`not_robots_policy_decision`、`raw_urls_not_returned`、`raw_topic_text_not_returned`、`raw_site_identifiers_not_returned`。
- 测试：`test_frontier_topic_velocity_recrawl_plan_assigns_band_intervals_and_decision_log_size`、`test_frontier_topic_velocity_recrawl_plan_rejects_invalid_inputs`、`test_frontier_topic_velocity_recrawl_plan_route_delegates_to_helper`、`test_frontier_topic_velocity_recrawl_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95ak 主线三补强：generated accuracy improvement tracking plan（迭代 95ak）

直接回应用户主线三目标的关键句："也需要在运行中不断变得更准确"。承接 `webarena/`（task-level benchmark）、`great-expectations/`（validation outcome）、`evidently/`（drift monitoring）和 `openlineage/`（run/dataset versioning），把"每个 script 在版本切换时的准确度是否真的提升"做成只读容量计划。它是 `usefulness_pressure_profile`（runtime per-run signals）与 `extraction_schema_migration_plan`（version 之间的 saved_records 储存）之间缺的一层：**version 之间的 PROMOTION DECISION**。

- 新增 `GeneratedScriptRunService.accuracy_improvement_tracking_plan()` 和 HTTP `GET /api/generated-scripts/accuracy-improvement-tracking-plan`。
- 响应 profile 为 `webarena-great-expectations-inspired-generated-accuracy-improvement-tracking-plan-v1`，source 为 `generated_script_runs.accuracy_improvement_tracking_plan`。
- `tracking_model=per_script_version_benchmark_accuracy_metric_history_with_monotone_promotion_gate`，默认按 10 000 scripts、4 versions/year、5 years horizon = 200 000 versions、5 accuracy metrics（field_fill_rate / schema_validation_pass_rate / provenance_coverage_rate / confidence_above_threshold_rate / false_positive_estimate_rate）、100 benchmark sample/version、96 B history row、160 B regression alert row、16 KiB benchmark fixture/url 和 1024 shards 估算。
- 输出 `accuracy_history`（row_count = total_versions × metric_count，row_shape 含 `metric_kind`、`metric_value_bucket`、`benchmark_fixture_version`、`recorded_at_day`，`raw_url_persisted=false`、`raw_field_value_persisted=false`）、`regression_alerts`（`expected_alert_rate_of_total_versions=0.05`、row_shape 含 `from/to_extraction_schema_version`、`regressed_metric_kind`、`alert_status`，terminal states 含 `reviewer_approved_promotion_anyway`、`reviewer_blocked_promotion`、`auto_blocked_promotion_pending_review`）、`benchmark_fixtures`（`fixture_kind=frozen_capture_id_set_with_expected_field_payload_digest`、`rotation_policy=append_only_per_version_no_destructive_rewrite`）和 sharding。
- `accuracy_improvement_contract` 明确：`monotone_promotion_gate=promote_v_n_plus_1_only_if_no_required_metric_regresses_more_than_tolerance`、`tolerance_bucket=metric_value_bucket_at_or_within_one_bucket_of_prior_best`、`reviewer_can_override_monotone_gate_with_recorded_reason=true`、`rollback_to_prior_version_keeps_its_own_accuracy_history=true`、`no_destructive_overwrite_of_accuracy_history=true`、`benchmark_fixture_is_version_pinned=true`、`false_positive_estimate_uses_reviewer_label_or_provenance_failure=true`。
- `complement_with` 明确与 `extraction_schema_migration_plan`（前者管 records 存储，本计划管 PROMOTION DECISION）、`saved_information_yield_plan`（accuracy improvement 驱动更高 typed field yield）、`usefulness_pressure_profile`（前者是 runtime per-run signals，本计划是 project horizon 上的 per-version aggregate history）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_benchmark_executor`、`not_runtime_metric_writer`、`not_runtime_alert_writer`、`not_runtime_promotion_gate`、`not_runtime_rollback_decision`、`not_replacement_for_evaluation_repair_loop`、`not_replacement_for_usefulness_pressure_profile`、`not_reviewer_workflow_executor`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`raw_metric_thresholds_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_accuracy_improvement_tracking_plan_sizes_per_version_history_and_benchmark_fixtures`、`test_generated_accuracy_improvement_tracking_plan_rejects_invalid_inputs`、`test_generated_crawler_accuracy_improvement_tracking_plan_route_delegates_inputs`、`test_generated_crawler_accuracy_improvement_tracking_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95al 跨主线补强：system storage envelope summary（迭代 95al）

把本会话新增的存储相关 capacity plan（95ad chunk dedupe、95ae tier readiness、95ai derived corpus、95ag saved information yield）汇总成 operator 的单一总体视图，回应用户"千亿次爬取,需要有能容纳这个数量级的最佳架构,数据尽量不要太复杂,减少存储量需求"。每层各自独立计算 baseline 与 after_savings；aggregate 是层总和，不是单一全局 savings rate。

- 新增 `capture_system_storage_envelope_summary()` 和 HTTP `GET /api/captures/system-storage-envelope-summary`。
- 响应 profile 为 `webarchiver-system-storage-envelope-summary-v1`，source 为 `application.capture_manifest.capture_system_storage_envelope_summary`。
- `summary_model=four_independent_layers_raw_payload_tier_evidence_derived_corpus_ai_extraction_each_with_own_baseline`。
- `layers` 输出四个独立 layer：
  - **a_raw_payload**：baseline = capture_count × avg_payload_bytes（无 dedupe）；after = revisit-skipped 与 CDC chunk-dedupe 双层之后。`savings_layers_applied=[warc_revisit_per_response_dedupe, cdc_chunk_dedupe]`。
  - **b_tier_evidence**：baseline = 假设全部升级到 tier-L；after = tier-B 全员 + tier-A × promotion_rate + tier-L × promotion_rate。
  - **c_derived_corpus**：baseline = 全部 captures 都生成 WAT+WET；after = 仅 coverage_rate 比例覆盖。
  - **d_ai_extraction**：baseline = 全部 captures 都保 readable_text；after = AI coverage × ai_extracted + fallback × baseline。
- `aggregate`：`baseline_pebibytes / after_savings_pebibytes / savings_pebibytes / savings_rate_vs_baseline`，`aggregation_kind=sum_of_layer_totals_each_with_own_baseline`。
- `envelope_contract` 明确：`raw_warc_remains_primary_anchor_evidence=true`、`no_layer_replaces_raw_warc=true`、`layer_baselines_are_not_a_shared_single_global_baseline=true`、`layer_savings_do_not_compose_arithmetically_into_one_savings_rate=true`、`operator_should_review_each_underlying_plan_for_full_contract=true`、`no_runtime_storage_decision_taken_by_this_summary=true`。
- `complement_with` 把 link graph storage（95af）明确标识为 *independent subsystem not included in capture storage envelope*，避免把 url 链接图存储与 capture 存储混计。
- limitations 明确 `summary_only`、`no_runtime_storage_decision`、`independent_layers_treated_additively_not_overlap_modeled`、`layer_baselines_are_per_layer_not_shared`、`not_replacement_for_individual_capacity_plans`、`not_replacement_for_capture_manifest`、`not_warc_writer`、`not_wacz_builder`、`raw_urls_not_returned`、`payload_bytes_not_read`、`artifact_paths_not_returned`、`raw_field_values_not_returned`。
- 测试：`test_capture_system_storage_envelope_summary_aggregates_four_independent_storage_layers`、`test_capture_system_storage_envelope_summary_rejects_invalid_inputs`、`test_system_storage_envelope_summary_route_returns_aggregate_descriptor`、`test_system_storage_envelope_summary_route_rejects_invalid_inputs` 和 `test_capture_routes_exist` 增补 `system_storage_envelope_summary` 覆盖。

### 12.95am 主线二补强：frontier exploration logged-bandit plan（迭代 95am）

承接 `open-bandit-pipeline/` 与 `vowpal-wabbit/` 外部研究，承接 12.95ab `frontier_ranking_feedback_readiness_profile` 和 12.85z OPIC cash plan，把"frontier 在不同 scheduling strategy descriptor 之间 explore vs exploit"的边界做成只读 capacity 计划。这是回应用户"要在爬取过程中不断进行机器学习改进判断"中尚未覆盖的 *strategy descriptor 选择层面* 学习。

- 新增 `frontier_exploration_bandit_plan()` 和 HTTP `GET /api/frontier/exploration-bandit-plan`。
- 响应 profile 为 `open-bandit-vowpal-wabbit-inspired-frontier-exploration-bandit-plan-v1`，source 为 `scheduler.url_identity.frontier_exploration_bandit_plan`。
- `bandit_model=epsilon_greedy_decaying_off_policy_logged_bandit_over_strategy_descriptor_arms`，默认按 10 亿 frontier decisions/day、6 arm kinds（bfs / dfs / best_first_by_topic_score / branch_yield / opic_cash / revisit_priority）、`initial_exploration_rate=0.20`、`exploration_rate_decay_per_week=0.95`、52 周窗口、96 B logged_bandit row、64 B arm_reward_history row 和 1024 shards 估算。
- 输出 `logged_bandit_layer`（row_shape 含 `selected_arm_id`、`propensity_bucket`、`observed_reward_bucket`、`context_bucket_topic_score_and_host_band`、`policy_version`，`raw_url_persisted=false`、`raw_arm_definition_persisted=false`）、`arm_reward_history`（per arm per day per shard 桶化 counts + rewards）、`exploration_rate_schedule`（per week 表）和 sharding。
- `bandit_contract` 明确：`exploration_is_epsilon_greedy_decaying_weekly=true`、`exploitation_is_top_arm_by_average_reward_within_context=true`、`promotion_to_new_default_strategy_descriptor_requires_reviewer_approval=true`、`off_policy_evaluation_uses_propensity_score=true`、`arm_set_is_versioned_no_destructive_arm_removal=true`、`reward_signal_combines_topic_yield_and_capture_acceptance_and_revisit_pressure=true`、`host_budget_and_robots_policy_still_apply_per_decision=true`。
- `complement_with` 明确与 `frontier_ranking_feedback_readiness_profile`（reward signal source）、`topic_velocity_recrawl_plan`（context feature）、`frontier_opic_cash_capacity_plan`（OPIC 是一个 arm）、`frontier_reward_training_snapshot_manifest_plan`（manifest plan 治理 offline 导出）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_arm_selector`、`not_runtime_reward_writer`、`not_runtime_policy_executor`、`not_off_policy_evaluation_runtime`、`not_strategy_descriptor_promotion_decision`、`not_replacement_for_frontier_runner`、`not_replacement_for_topic_review_scorer_promotion`、`raw_urls_not_returned`、`raw_arm_definition_not_returned`、`raw_reward_signal_not_returned`、`raw_context_features_not_returned`。
- 测试：`test_frontier_exploration_bandit_plan_sizes_logged_bandit_and_arm_reward_history`、`test_frontier_exploration_bandit_plan_rejects_invalid_inputs`、`test_frontier_exploration_bandit_plan_route_delegates_to_helper`、`test_frontier_exploration_bandit_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95an 主线三补强：generated provenance audit ledger plan（迭代 95an）

承接 `openlineage/`、`archivematica/`、`guardrails-ai/`、`mlflow-model-registry/` 外部研究，把"每个 saved_record 究竟由哪次 AI run、哪个 prompt artifact、哪个 model 版本、哪位 reviewer 签批产生"的边界做成 append-only audit ledger 容量计划。这是法律/审计追溯链在十亿级 AI 抽取场景下的硬约束。

- 新增 `GeneratedScriptRunService.provenance_audit_ledger_plan()` 和 HTTP `GET /api/generated-scripts/provenance-audit-ledger-plan`。
- 响应 profile 为 `openlineage-archivematica-inspired-generated-provenance-audit-ledger-plan-v1`，source 为 `generated_script_runs.provenance_audit_ledger_plan`。
- `ledger_model=append_only_provenance_run_ledger_plus_prompt_artifact_index_plus_model_version_registry`，默认按 10 000 scripts × 12 runs/year × 5 years = 600 000 runs、256 B provenance row、128 B prompt artifact row、256 B model version row、每 script 4 个 distinct prompt artifacts、20 distinct model versions 和 1024 shards 估算。
- 输出 `provenance_ledger`（row_shape 含 `run_id`、`script_id`、`extraction_schema_version`、`prompt_artifact_digest_prefix`、`model_version_id`、`code_artifact_digest_prefix`、`reviewer_id`、`approval_status`、`approval_timestamp_day`、`policy_version`，`append_only=true`，`raw_prompt_persisted=false`、`raw_completion_persisted=false`、`raw_script_source_persisted=false`、`raw_url_persisted=false`）、`prompt_artifact_index`（off-database digest-keyed artifact storage strategy）、`model_version_registry`（`registry_kind=append_only_versioned_no_destructive_removal`）和 sharding。
- `audit_ledger_contract` 明确：`append_only_no_destructive_overwrite=true`、`every_run_writes_a_row_before_emitting_any_saved_record=true`、`approval_status_terminal_states=[draft, trial_accepted, trial_rejected, promoted, demoted, rolled_back]`、`saved_records_link_to_provenance_via_run_id_and_extraction_schema_version=true`、`reviewer_approval_signs_the_provenance_row_at_promotion_time=true`、`model_version_registry_is_required_before_any_run_references_a_version=true`、`deletion_of_provenance_row_is_NOT_supported_without_legal_workflow=true`。
- `complement_with` 明确与 `extraction_schema_migration_plan`（saved_record 链回 schema 版本）、`accuracy_improvement_tracking_plan`（accuracy_history 引用 provenance run_id）、`saved_information_yield_plan`（saved_record_index 携带 provenance run_id）、`usefulness_pressure_profile`（runtime signals 可与 provenance 离线 join）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_ledger_writer`、`not_runtime_prompt_artifact_writer`、`not_runtime_model_version_registry_writer`、`not_reviewer_workflow_executor`、`not_legal_deletion_workflow`、`not_replacement_for_extraction_schema_migration_plan`、`not_replacement_for_accuracy_improvement_tracking_plan`、`raw_prompts_not_returned`、`raw_completions_not_returned`、`raw_script_source_not_returned`、`raw_urls_not_returned`、`raw_field_values_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_provenance_audit_ledger_plan_sizes_append_only_run_ledger_and_indices`、`test_generated_provenance_audit_ledger_plan_rejects_invalid_inputs`、`test_generated_crawler_provenance_audit_ledger_plan_route_delegates_inputs`、`test_generated_crawler_provenance_audit_ledger_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95ao 跨主线补强：frontier system storage envelope summary（迭代 95ao）

承接 12.95al `capture_system_storage_envelope_summary` 的方法，把本会话新增的 frontier 侧存储 capacity plan（95af link graph compression、95aj topic velocity recrawl、95am exploration bandit）+ URL state row sizing + attempt retention pointer 汇总成 operator 单一视图。明确与 capture envelope 是 *两个独立子系统*，不可算术相加。

- 新增 `frontier_system_storage_envelope_summary()` 和 HTTP `GET /api/frontier/system-storage-envelope-summary`。
- 响应 profile 为 `webarchiver-frontier-system-storage-envelope-summary-v1`，source 为 `scheduler.url_identity.frontier_system_storage_envelope_summary`。
- `summary_model=five_independent_layers_url_state_link_graph_topic_velocity_logged_bandit_attempt_retention_each_with_own_baseline`。
- 默认按 10 亿 URL、1000 亿 arc、10M topic-site pair、10 亿 frontier decision/day、256 B topic_frontier_state row、192 B ready_queue row、64 B naive arc / 6 B varint arc / 4 bit webgraph arc / 16 B vertex index、64 B velocity_history row、96 B logged_bandit row、64 B arm_reward row、6 arm、7-day bandit window、1024 shards 估算。
- 输出五层：
  - **a_url_state**：topic_frontier_state_bytes + ready_queue_hot_bytes。
  - **b_link_graph**：报告 naive / varint / webgraph_bv / vertex_index 全部 size；`default_representation=varint_delta_arc_stream`；`vs_naive_savings_pebibytes`。
  - **c_topic_velocity_history**：row_bytes × pair_count。
  - **d_logged_bandit**：decision_bytes（per day × window_days）+ arm_reward_bytes；明确 *bounded to bandit_window_days* 而非全 project horizon。
  - **e_attempt_retention_pointer**：`size_kind=reported_pointer_only_no_re_computation`，不进入 aggregate；retention/compaction sizing 在 `frontier_attempt_retention_plan` 处保留。
- `aggregate.aggregation_kind=sum_of_layer_totals_excluding_attempt_retention_pointer`。
- `envelope_contract` 明确：`raw_warc_remains_capture_side_anchor=true`、`frontier_subsystem_storage_is_separate_from_capture_subsystem_storage=true`、`link_graph_default_representation_is_varint_delta_arc_stream_not_webgraph_bv=true`、`webgraph_bv_remains_cold_tier_only=true`、`logged_bandit_layer_is_bounded_to_bandit_window_days_not_project_horizon=true`、`attempt_retention_is_pointer_only_summary_does_not_double_count=true`、`operator_should_review_each_underlying_plan_for_full_contract=true`、`no_runtime_storage_decision_taken_by_this_summary=true`。
- `complement_with.capture_system_storage_envelope_summary=this_summary_covers_frontier_subsystem_and_must_not_be_summed_with_capture_summary_arithmetically`。
- limitations 明确 `summary_only`、`no_runtime_storage_decision`、`independent_layers_treated_additively_not_overlap_modeled`、`layer_baselines_are_per_layer_not_shared`、`attempt_retention_layer_is_a_pointer_only_size_not_included_in_aggregate`、`not_replacement_for_individual_capacity_plans`、`not_replacement_for_capture_system_storage_envelope_summary`、`raw_urls_not_returned`、`raw_arcs_not_returned`、`raw_topic_text_not_returned`、`raw_arm_definition_not_returned`、`raw_reward_signal_not_returned`。
- 测试：`test_frontier_system_storage_envelope_summary_aggregates_five_independent_layers`、`test_frontier_system_storage_envelope_summary_rejects_invalid_inputs`、`test_frontier_system_storage_envelope_summary_route_delegates_to_helper` 覆盖。

### 12.95ap 跨主线 1+2+3 收口：user topic intent ledger plan（迭代 95ap）

承接 `hyphe/` 的 human-in-the-loop topic 构造、`label-studio/` 的 review task export、`openlineage/` 的 run/dataset lineage、`archivematica/` 的 PREMIS event/agent metadata，把用户主线最终态"最后可以进化成对网站的爬虫(比如定期搜索爬取改网站中我需要的主题信息)"做成端到端的 append-only ledger 容量计划。这是 user intent → topic_profile → generated_script → recurring_schedule → provenance_audit → accuracy_history 的硬约束链。

- 新增 `GeneratedScriptRunService.user_topic_intent_ledger_plan()` 和 HTTP `GET /api/generated-scripts/user-topic-intent-ledger-plan`。
- 响应 profile 为 `hyphe-label-studio-inspired-generated-user-topic-intent-ledger-plan-v1`，source 为 `generated_script_runs.user_topic_intent_ledger_plan`。
- `ledger_model=append_only_user_topic_intent_ledger_linking_topic_profile_to_generated_script_to_recurring_schedule_to_provenance_audit_to_accuracy_history`，默认按 1M user_topic_intent、5 pivot sites/intent、256 B intent row、512 B topic_profile row、96 B transition row、每 intent 6 state transitions、`expected_active_intent_ratio=0.4` 和 1024 shards 估算。
- 输出 `user_topic_intent_ledger`（row_shape 含 `intent_id`、`user_id`、`topic_label_bucket`、`topic_profile_id`、`pivot_site_id_set_digest`、`current_state`、`active_recurring_schedule_id`、`generated_script_id_set_digest`、`policy_version`，`append_only=true`、`raw_user_id_persisted=false`、`raw_topic_label_persisted=false`、`raw_pivot_site_url_persisted=false`）、`topic_profile_index`（含 `positive_term_count_bucket`、`negative_term_count_bucket`、`uncertainty_threshold_bucket`、`scorer_version_id`，`raw_term_strings_persisted=false`）、`intent_state_transition_log`（含 `from_state` / `to_state` / `reviewer_id` / `transition_reason_bucket`，`intent_state_terminal_states=[draft, approved, generating, running, paused, retired]`）、`pivot_site_summary` 和 sharding。
- `user_topic_intent_contract` 明确：`append_only_no_destructive_overwrite=true`、`intent_links_to_topic_profile_id_required_before_generating_state=true`、`intent_transition_to_running_requires_reviewer_approval=true`、`intent_retire_pauses_recurring_schedule_but_preserves_provenance_and_accuracy_history=true`、`user_id_and_topic_label_persisted_as_bucket_or_digest_only_not_raw_for_review_privacy=true`、`pivot_site_id_set_persisted_as_digest_for_audit_not_raw_url_list=true`、`operator_can_clone_intent_to_a_new_intent_id_for_topic_drift_without_destructive_overwrite=true`、`no_runtime_intent_state_transition_taken_by_this_plan=true`。
- `complement_with` 明确与 95an provenance_audit_ledger_plan（intent transition to running 必须引用 provenance run_id）、95ak accuracy_improvement_tracking_plan（intent running state 必须有 active accuracy_history row）、95ah extraction_schema_migration_plan（intent topic drift 触发 schema version 切换）、95aj topic_velocity_recrawl_plan（intent topic velocity band 输入到 pivot site recrawl interval）、existing recurring_schedule_capacity_plan（intent running state 拥有 active recurring_schedule_id）、95ag saved_information_yield_plan（intent 通过 generated_script_id_set 拥有 saved_records）、95am exploration_bandit_plan（logged bandit context 可加入 intent_id）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_intent_ledger_writer`、`not_runtime_topic_profile_writer`、`not_runtime_intent_state_transition_executor`、`not_runtime_generated_script_creator`、`not_runtime_recurring_schedule_creator`、`not_reviewer_workflow_executor`、`not_topic_drift_detector`、`not_replacement_for_topic_review`、`not_replacement_for_provenance_audit_ledger_plan`、`not_replacement_for_accuracy_improvement_tracking_plan`、`raw_user_id_not_returned`、`raw_topic_label_not_returned`、`raw_pivot_site_urls_not_returned`、`raw_term_strings_not_returned`、`raw_field_values_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_user_topic_intent_ledger_plan_ties_intent_to_topic_profile_script_schedule_provenance_accuracy`、`test_generated_user_topic_intent_ledger_plan_rejects_invalid_inputs`、`test_generated_crawler_user_topic_intent_ledger_plan_route_delegates_inputs`、`test_generated_crawler_user_topic_intent_ledger_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95aq 主线一补强：capture retention compliance lifecycle plan（迭代 95aq）

承接 `archivematica/`、`lockss/`、`s3-object-lock/` 外部研究 + GDPR Article 17 / DMCA Section 512 法律框架，把"什么时候 capture 应该被保留、redact、anonymize 或封锁"做成只读 lifecycle 容量计划。这是 10^11 capture 量级下 *合规义务 vs 归档承诺* 之间的硬约束链，与 95al envelope summary 正交（合规决策不改 storage baseline）。

- 新增 `capture_retention_compliance_lifecycle_plan()` 和 HTTP `GET /api/captures/retention-compliance-lifecycle-plan`。
- 响应 profile 为 `premis-gdpr-dmca-inspired-capture-retention-compliance-lifecycle-plan-v1`，source 为 `application.capture_manifest.capture_retention_compliance_lifecycle_plan`。
- `lifecycle_model=baseline_retention_plus_legal_hold_plus_user_redaction_plus_dmca_takedown_layers`，默认按 1000 亿 captures、10 年 baseline retention、`expected_legal_hold_rate=0.001`、`expected_user_redaction_request_rate=0.001`、`expected_dmca_takedown_rate=0.0005`、192 B redaction row、160 B legal_hold row、128 B retention_decision_log row 和 1024 shards 估算。
- 输出四个 subsets：
  - **baseline**：`deletion_gate=automatic_after_retention_years_only_if_no_compliance_subset_membership`。
  - **legal_hold**：`deletion_gate=blocked_until_reviewer_releases_legal_hold`，row_shape 含 `hold_ticket_id`、`hold_reason_bucket`、`hold_review_due_day`、`reviewer_id`、`policy_version`。
  - **user_redaction**：`redaction_kind=field_level_redaction_in_extraction_layer_warc_raw_preserved_under_sealed_access`，row_shape 含 `redaction_request_id`、`redacted_field_set_digest`、`request_reason_bucket`、`fulfilled_day`、`reviewer_id`。
  - **dmca_takedown**：`deletion_gate=access_blocked_no_destructive_deletion_warc_sealed_for_audit_evidence`，row shape 沿用 legal_hold。
- `retention_decision_log` row_shape 含 `decision_kind`、`from_subset`、`to_subset`、`reviewer_id`、`decision_reason_bucket`、`policy_version`，`raw_url_persisted=false`、`raw_redacted_field_value_persisted=false`、`raw_legal_text_persisted=false`。
- `compliance_contract` 明确：`warc_raw_response_preserved_unless_explicit_legal_destruction_order=true`、`user_redaction_is_field_level_in_extraction_layer_not_warc_delete=true`、`dmca_takedown_blocks_access_does_not_destroy_evidence=true`、`legal_hold_overrides_retention_timer_until_reviewer_release=true`、`reviewer_required_for_every_compliance_subset_transition=true`、`every_decision_appended_to_retention_decision_log=true`、`deletion_of_retention_decision_log_row_is_NOT_supported=true`、`compliance_subset_membership_is_versioned_via_policy_version=true`。
- `complement_with` 明确与 12.90z `preservation_event_log_capacity_plan`（每次 compliance transition 触发 PREMIS event）、95an `provenance_audit_ledger_plan`（field redaction 链回 provenance run_id）、95al `system_storage_envelope_summary`（compliance subsets 不改 envelope baseline）、12.92z `artifact_storage_object_lock_readiness_profile`（legal_hold 子集应使用 backend object lock）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_retention_executor`、`not_runtime_legal_hold_writer`、`not_runtime_redaction_executor`、`not_runtime_dmca_takedown_executor`、`not_reviewer_workflow_executor`、`not_replacement_for_legal_review_process`、`not_replacement_for_preservation_event_log`、`not_replacement_for_provenance_audit_ledger`、`raw_urls_not_returned`、`raw_redacted_field_values_not_returned`、`raw_legal_text_not_returned`、`raw_user_identity_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_capture_retention_compliance_lifecycle_plan_sizes_baseline_legal_redaction_dmca_subsets`、`test_capture_retention_compliance_lifecycle_plan_rejects_invalid_inputs`、`test_retention_compliance_lifecycle_plan_route_returns_descriptor`、`test_retention_compliance_lifecycle_plan_route_rejects_invalid_inputs` 和 `test_capture_routes_exist` 增补 `retention_compliance_lifecycle_plan` 覆盖。

### 12.95ar 主线三 Phase 2 收口：generated spec compilation readiness plan（迭代 95ar）

承接 `airbyte/`、`stagehand/`、`firecrawl/`、`outlines/`、`guardrails-ai/`、`robot-framework-browser/` 外部研究 + `webarchiver-evolution-roadmap.md` Phase 2 路线，把"AI 默认输出从 Python 源代码升级为 declarative spec quartet + 受控 runtime 编译"做成只读容量计划。这是 Phase 2 的核心硬约束——不再让模型在线生成 *可执行* Python，而是生成 *可审计* spec，由受控 runtime 编译为 adapter。

- 新增 `GeneratedScriptRunService.spec_compilation_readiness_plan()` 和 HTTP `GET /api/generated-scripts/spec-compilation-readiness-plan`。
- 响应 profile 为 `airbyte-stagehand-firecrawl-inspired-generated-spec-compilation-readiness-plan-v1`，source 为 `generated_script_runs.spec_compilation_readiness_plan`。
- `compilation_model=ai_emits_declarative_spec_quartet_site_profile_route_spec_extraction_spec_action_plan_compiled_by_controlled_runtime_with_python_fallback_for_unsupported_edges`，默认按 10 000 scripts × 2 active spec versions = 20 000 specs、每 spec 6 route_patterns × 12 action steps × 4 capability grants、512 B site profile / 192 B route_spec / 384 B extraction_spec / 192 B action_plan / 96 B capability grant / 32 KiB compiled adapter cache 和 1024 shards 估算。
- 输出 `spec_quartet`（四层 row_count + bytes + row_shape，全部 `raw_*_persisted=false`）、`capability_grants`（明确 10 个 capability_kind_set：requests_fetch / browser_navigate / browser_click / browser_wait / browser_scroll / extract_text / extract_structured / collect_links / emit_capture / emit_discovered_url）、`compiled_adapter_cache`（`cache_storage_strategy=object_keyed_by_spec_version_digest_referenced_from_provenance_audit_ledger`）、`python_fallback`（`promotion_gate=manual_reviewer_approval_via_route_package_acceptance`）和 sharding。
- `spec_compilation_contract` 明确：`ai_default_output_is_spec_quartet_not_python_source=true`、`controlled_runtime_compiles_spec_quartet_into_executable_adapter=true`、`every_action_plan_step_requires_an_explicit_capability_grant=true`、`spec_quartet_versioned_alongside_extraction_schema_version=true`、`python_fallback_only_for_edges_unsupported_by_spec_quartet_and_requires_route_package_governance=true`、`reviewer_promotion_required_before_compiled_adapter_runs_in_production=true`、`no_runtime_eval_of_ai_generated_python_without_reviewer_approval=true`。
- `complement_with` 明确与 95ah `extraction_schema_migration_plan`（spec quartet 版本驱动 schema migration）、95an `provenance_audit_ledger_plan`（compiled adapter cache 引用自 provenance run row）、95ag `saved_information_yield_plan`（spec 编译不改 per-capture yield）、95ap `user_topic_intent_ledger_plan`（intent generating state 必须产 spec quartet 而非 Python source）、95am `frontier_exploration_bandit_plan`（spec 编译与 strategy descriptor arm 选择正交）的关系。
- limitations 明确 `capacity_plan_only`、`contract_plan_only`、`not_runtime_spec_compiler`、`not_runtime_adapter_executor`、`not_runtime_capability_grant_writer`、`not_runtime_python_fallback_runner`、`not_reviewer_workflow_executor`、`not_replacement_for_route_package_governance`、`not_replacement_for_extraction_schema_migration_plan`、`raw_selector_not_returned`、`raw_field_definitions_not_returned`、`raw_url_pattern_not_returned`、`raw_python_source_not_returned`、`raw_compiled_adapter_bytes_not_returned`、`artifact_paths_not_returned`。
- 测试：`test_generated_spec_compilation_readiness_plan_sizes_quartet_capability_grants_and_adapter_cache`、`test_generated_spec_compilation_readiness_plan_rejects_invalid_inputs`、`test_generated_crawler_spec_compilation_readiness_plan_route_delegates_inputs`、`test_generated_crawler_spec_compilation_readiness_plan_route_rejects_invalid_inputs` 覆盖。

### 12.95as 主线一 storage inventory ledger reconciliation profile（迭代 95as）

承接 S3 Inventory / Ozone namespace reconciliation 思路和前序 `artifact_storage_inventory_manifest_runs` compact ledger，把单 manifest run evidence 推进到只读 ledger reconciliation evidence，但保持边界清楚：它不是跨 manifest consistent snapshot 或 delete / repair executor。

- 新增 `artifact_storage_inventory_manifest_ledger_reconciliation_profile()`、CLI `artifact-storage-inventory-manifest-ledger-reconciliation-profile --limit 100` 和 HTTP `GET /api/captures/artifact-storage-inventory-manifest-ledger-reconciliation-profile`。
- 响应 profile 为 `s3-inventory-inspired-artifact-storage-inventory-manifest-ledger-reconciliation-profile-v1`，source 为 `artifact_storage_inventory_manifest_runs_compact_ledger`。
- bounded 扫描最近 `artifact_storage_inventory_manifest_runs` rows，汇总 `run_count`、`complete_manifest_run_count`、distinct / duplicate cursor count、`ingest_status_counts`、manifest bytes / row scan / inventory object / active reference / referenced inventory / orphan / missing totals。
- `ledger_rows` 只返回 ledger id、run id、worker、inventory cursor hash prefix、manifest key hash prefix、prefix hash prefix、format、complete flag、status、counts 和 created_at；不返回 raw manifest key、raw inventory key、raw URL、payload bytes 或 artifact path。
- execution policy 明确 `metadata_only=true`、`inventory_manifest_read=false`、`inventory_manifest_ledger_read=true`、`live_storage_listing_read=false`、`payload_bytes_read=false`、`delete_execution=false`、`repair_execution=false`、`object_lock_verified=false`。
- limitations 明确 `bounded_inventory_manifest_ledger_reconciliation_profile`、`metadata_only_ledger_scan`、`not_inventory_manifest_reader`、`not_cross_manifest_consistent_snapshot`、`not_delete_execution`、`not_repair_execution`、`not_object_lock_verification`、`not_exactly_once_worker_runtime`。
- 测试：`test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_summarizes_compact_rows`、`test_artifact_storage_inventory_manifest_ledger_reconciliation_profile_rejects_invalid_limit`、CLI parser / dispatch tests、capture route delegation / 400 tests 和 documentation baseline 覆盖。

### 12.95at 主线一 payload fixity work-item inline heartbeat evidence（迭代 95at）

承接 `artifact_storage_fixity_work_items` token-checked heartbeat primitive 和 queue-consuming verifier daemon，本轮把 verifier claim 后的运行时状态推进到真实 heartbeat evidence。关键边界是：这是 inline claim heartbeat，不是后台 heartbeat loop、worker process probe 或多 worker fleet。

- `verify_next_artifact_storage_payload_fixity_work_item()` 在成功 claim work item 后，先调用 `heartbeat_artifact_storage_payload_fixity_work_item()` 写入 `reading_payload` heartbeat，再读取 payload bytes、写 result ledger 并 complete / retry / fail。
- verifier run profile 继续返回 `artifact-storage-payload-fixity-work-item-verifier-run-v1`，新增 sanitized `heartbeat` evidence；不返回 raw claim token、raw URL、payload bytes、artifact path 或完整 storage key。
- `run_artifact_storage_payload_fixity_work_item_verifier_daemon()` 输出 `heartbeat_write_count_total`，execution policy 增加 `worker_heartbeat_write=true`。
- limitations 增加 `inline_claim_heartbeat_only` 并继续保留 `not_background_heartbeat_loop`，避免把 inline heartbeat 误读为后台 liveness loop。
- 文档同步 `docs/architecture.md`、`docs/schema.md`、`docs/operator-quickstart.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_verify_next_artifact_storage_payload_fixity_work_item_consumes_queue_and_writes_result_ledger`、`test_verify_next_artifact_storage_payload_fixity_work_item_retries_read_error` 和 `test_run_artifact_storage_payload_fixity_work_item_verifier_daemon_consumes_until_max_ticks` 覆盖。

### 12.95au 主线一 compact preservation event log writer（迭代 95au）

承接 PREMIS / Archivematica preservation event log capacity plan，本轮把 preservation event ledger 从 sizing 推进到最小持久 writer。关键边界是：这是 compact append-only event fact，不是 full PREMIS store、METS writer、format registry、rights workflow、payload verifier、repair executor 或访问控制系统。

- 新增迁移 0054 和 ORM `PreservationEventLog` / `preservation_event_log`。
- 表字段保存 `event_key`、`preservation_event_id`、event day/type/outcome/detail bucket、object identifier sha256 hash / prefix、object/payload digest prefix、size bucket、agent/linking object hash prefix、capture/artifact 关联和 compact `event_json`。
- 新增 `record_capture_preservation_event()` 和 HTTP `POST /api/captures/preservation-event-log`，返回 `premis-inspired-compact-preservation-event-log-write-v1`。
- ledger policy 明确 `append_only=true`、`object_identifier_stored_as_hash=true`、`raw_url_persisted=false`、`raw_object_identifier_persisted=false`、`payload_bytes_persisted=false`、`artifact_path_persisted=false`、`raw_event_detail_persisted=false`。
- limitations 明确 `compact_preservation_event_writer`、`single_event_append_only`、`not_full_premis_store`、`not_mets_writer`、`not_format_registry`、`not_rights_management_system`、`not_payload_fixity_verifier`、`not_repair_execution` 和 `not_access_control_decision`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_record_capture_preservation_event_writes_compact_append_only_event_without_raw_identifiers`、`test_record_capture_preservation_event_rejects_invalid_input_without_write`、route delegation / 400 tests、`test_preservation_event_log_table_columns_and_indexes`、`test_preservation_event_log_migration_metadata` 和 documentation baseline 覆盖。

### 12.95av 主线二/四 durable search index work queue（迭代 95av）

承接 Lucene / Tantivy / OpenSearch / Vespa 的 index writer / worker queue 边界，本轮把搜索索引从手动 reindex 和单进程 bounded refresh 推进到最小 durable incremental queue。关键边界是：这是 PostgreSQL FTS `capture_search_documents` 的单 work item consumer，不是分布式搜索后端、segment merge scheduler、query fanout executor 或完整 worker fleet。

- 新增迁移 0055 和 ORM `SearchIndexWorkItem` / `search_index_work_items`。
- 表字段保存 `queue_key`、capture kind/id、source、status、attempt/lease、last result/error 和 compact `work_item_json`；唯一 `queue_key` 防止同一 capture 重复入队，ready / capture / claim lease 索引用于后续 worker 消费。
- 新增 `enqueue_capture_search_index_work_item()` 和 CLI `search-index-enqueue --capture-kind get|post --capture-id ... --source ...`，返回 `search-index-work-queue-enqueue-v1`；重复 queue key 会返回 `skipped_existing`。
- 新增 `process_next_search_index_work_item()` 和 CLI `search-index-work-item --worker-id ...`，claim 一个到期 pending row，读取 bounded artifact preview，调用现有 `build_capture_search_document()` / upsert 路径写 `capture_search_documents`，成功 complete，失败按 retry delay 回到 pending 或耗尽 attempts 后 failed，返回 `search-index-work-item-consumer-run-v1`。
- queue row 和 profile 明确 `raw_url_persisted=false`、`payload_bytes_persisted=false`、`artifact_path_persisted=false`，只保存 capture kind/id、source、attempt/lease 和 compact metadata。
- limitations 明确 `durable_incremental_search_index_queue`、`single_search_index_work_item_consumer`、`bounded_payload_preview_read`、`postgres_fts_capture_search_documents_only`、`not_distributed_search_backend`、`not_lucene_tantivy_opensearch_vespa_writer`、`not_segment_merge_scheduler`、`not_query_fanout_executor` 和 `not_exactly_once_worker_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_enqueue_capture_search_index_work_item_writes_compact_queue_row`、`test_process_next_search_index_work_item_indexes_capture_and_completes_queue_row`、`test_process_next_search_index_work_item_retries_failed_capture_index`、CLI parser / dispatch tests、`test_search_index_work_item_table_columns_and_indexes`、`test_search_index_work_items_migration_metadata` 和 documentation baseline 覆盖。

### 12.95aw 主线二/四 search index work item daemon（迭代 95aw）

承接 95av 的 durable search index work queue，本轮把单次 `search-index-work-item` 消费推进到可由 compose profile 长期运行的单进程 daemon。关键边界是：这是 queue consumer loop，不是 search worker fleet、覆盖率修复 sweeper、Lucene/Tantivy/OpenSearch/Vespa writer、segment merge scheduler 或 query fanout executor。

- 新增 CLI `search-index-work-item-daemon --worker-id ... --tick-interval-seconds ... --visibility-timeout-seconds ... --retry-delay-seconds ... --max-ticks ...`。
- 新增 `run_search_index_work_item_daemon()`，每 tick 创建 session，调用 `process_next_search_index_work_item()`，成功提交，异常回滚；默认每 tick 消费 1 个到期 work item，并可用 `--max-work-items-per-tick` / `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK` 提高到 bounded tick 批量。
- 输出 profile 为 `search-index-work-item-daemon-run-v1`，汇总 `indexed_count_total`、`completed_work_item_count_total`、`retried_work_item_count_total`、`failed_work_item_count_total`、`idle_tick_count_total` 和 `tick_result_counts`。
- 新增 docker compose profile `search-index-work-item`，执行 `webarchiver search-index-work-item-daemon`，并暴露 `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_WORKER_ID`、`WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_TICK_INTERVAL_SECONDS`、`WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_VISIBILITY_TIMEOUT_SECONDS` 和 `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RETRY_DELAY_SECONDS`。
- limitations 明确 `single_process_search_index_work_item_daemon`、`single_search_index_work_item_consumer`、`bounded_search_index_work_items_per_tick`、`durable_incremental_search_index_queue`、`bounded_payload_preview_read`、`postgres_fts_capture_search_documents_only`、`not_distributed_search_backend`、`not_lucene_tantivy_opensearch_vespa_writer`、`not_segment_merge_scheduler`、`not_query_fanout_executor` 和 `not_exactly_once_worker_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：parser / dispatch、daemon success / rollback、compose asset 和 documentation baseline 覆盖。

### 12.95ax 主线二/四 search index work queue lag profile（迭代 95ax）

承接 95av / 95aw 的 durable search index work queue，本轮补上 queue lag / retry / expired-claim pressure 的只读观测面。关键边界是：这是 bounded metadata profile，不是完整队列扫描、repair sweeper、worker liveness probe、告警系统或分布式搜索后端。

- 新增 `search_index_work_queue_lag_profile()`、CLI `search-index-work-queue-lag-profile --limit 100` 和 HTTP `GET /api/search/work-queue-lag-profile`。
- 响应 profile 为 `search-index-work-queue-lag-profile-v1`，source 为 `search_index_work_items`。
- profile 对 `search_index_work_items` 做 `limit + 1` bounded sample，输出 `sample_coverage.limit`、`sampled_work_item_count` 和 `work_item_sample_truncated`，避免把 bounded sample 误读为完整 queue scan。
- 汇总 `queue_status_counts`、`result_status_counts`、`error_kind_counts`、`pending_due_count`、`pending_delayed_count`、`retry_pending_count`、`claimed_active_count`、`claimed_expired_count`、`oldest_due_age_seconds` 和 `oldest_expired_lease_age_seconds`。
- bounded `work_item_profiles` 只返回 work item id、`queue_key_hash_prefix`、capture kind/id、source、status、attempt/max attempts、next-attempt/lease lag、last result/error kind，以及 `raw_url_returned=false`、`payload_bytes_returned=false`、`artifact_path_returned=false`。
- execution policy 明确 `metadata_only=true`、`bounded_queue_sample=true`、`payload_bytes_read=false`、`search_document_write=false`、`queue_mutation=false` 和 `raw_urls_returned=false`。
- limitations 明确 `bounded_search_index_work_queue_lag_profile`、`metadata_only_queue_sample`、`not_full_queue_scan`、`not_queue_repair_sweeper`、`not_worker_liveness_probe`、`not_distributed_search_backend`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_search_index_work_queue_lag_profile_summarizes_bounded_queue_without_raw_values`、CLI parser / dispatch、route delegation / invalid limit、app route mount 和 documentation baseline 覆盖。

### 12.95ay 主线二/四 search index coverage repair enqueue sweep（迭代 95ay）

承接 durable search index work queue 和 lag profile，本轮把“发现 capture 已存在但 search document 缺失”的覆盖率修复推进到可恢复队列入口。关键边界是：这是 metadata-only bounded enqueue sweeper，不是索引 worker、payload reader、完整队列扫描、后台 repair fleet 或分布式搜索后端。

- 新增 `enqueue_missing_capture_search_index_work_items()`、CLI `search-index-coverage-repair-enqueue-sweep --limit 100` 和 HTTP `POST /api/search/coverage-repair-enqueue-sweep`。
- 响应 profile 为 `search-index-coverage-repair-enqueue-sweep-v1`，source 为 `capture_search_documents_coverage_repair`。
- sweeper 对 GET/POST capture 中缺少 `capture_search_documents` 的 bounded candidates 做 `limit + 1` sample，输出 `candidate_count` 和 `candidate_sample_truncated`，避免把 bounded repair pass 误读为完整覆盖率修复。
- 每个 candidate 用 `search-index:{sha256(capture_kind:capture_id)}` queue key 幂等写入 `search_index_work_items`；已有同 queue key 时返回 `skipped_existing_work_item`，新写入时 `source=coverage_repair_sweeper`，`work_item_json.repair_source=missing_capture_search_document_sweeper`。
- `repair_profiles` 只返回 capture kind/id、`queue_key_hash_prefix`、repair result、work item id/status 和 `raw_url_returned=false`、`payload_bytes_returned=false`、`artifact_path_returned=false`。
- execution policy 明确 `metadata_only=true`、`missing_search_document_scan=true`、`durable_queue_enqueue=true`、`payload_bytes_read=false`、`search_document_write=false` 和 `raw_urls_returned=false`。
- limitations 明确 `bounded_search_index_coverage_repair_enqueue_sweep`、`durable_queue_enqueue_only`、`metadata_only_missing_search_document_scan`、`not_search_index_worker`、`not_payload_reader`、`not_distributed_search_backend`、`not_lucene_tantivy_opensearch_vespa_writer`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_enqueue_missing_capture_search_index_work_items_writes_compact_repair_queue_rows`、`test_enqueue_missing_capture_search_index_work_items_skips_existing_queue_row`、CLI parser / dispatch、route delegation / rollback、app route mount 和 documentation baseline 覆盖。

### 12.95az 主线二/四 background search index coverage repair tick（迭代 95az）

承接 95ay 的 manual/API coverage repair enqueue sweep，本轮把 search index 覆盖率修复入队接入后台维护 loop。关键边界是：这是 background metadata-only enqueue tick，不是 search index worker、payload reader、告警系统、worker fleet 或分布式搜索后端。

- `BackgroundMaintenanceConfig` 新增 `search_index_coverage_repair_interval_seconds` 和 `search_index_coverage_repair_batch_size`，默认分别为 30 秒和 100。
- `BackgroundMaintenanceService.tick_search_index_coverage_repair()` 调用 `enqueue_missing_capture_search_index_work_items(session, limit=..., source="background_maintenance_coverage_repair")`，成功后提交 session，异常回滚并记录 `last_error`。
- `start()` 会在 background maintenance enabled 时启动 `_search_index_coverage_repair_loop()`，按 `WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS` 周期运行。
- `/health` 的 `background_maintenance` snapshot 新增 `search_index_coverage_repair` 子任务，暴露 tick/error/advisory lock 状态。
- 多实例部署可用 `WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=true`，该 tick 使用 advisory lock key `background-maintenance:search-index-coverage-repair`。
- `.env.example` 和 docker compose `background-maintenance` profile 新增 `WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_INTERVAL_SECONDS` / `WEBARCHIVER_SEARCH_INDEX_COVERAGE_REPAIR_BATCH_SIZE`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_tick_search_index_coverage_repair_enqueues_missing_documents_and_commits`、failure / advisory lock tests、enabled loop test、env parsing、deployment assets 和 documentation baseline 覆盖。

### 12.95ba 主线二/四 search index work queue alert profile（迭代 95ba）

承接 95ax 的 lag profile，本轮补上从 queue lag / retry / expired claim pressure 派生的低基数告警画像。关键边界是：这是 bounded metadata-only alert profile，不是 Prometheus rule engine、notification delivery、on-call 管道、完整队列扫描、worker liveness probe 或分布式搜索后端。

- 新增 `search_index_work_queue_alert_profile()`、CLI `search-index-work-queue-alert-profile --limit 100` 和 HTTP `GET /api/search/work-queue-alert-profile`。
- 响应 profile 为 `search-index-work-queue-alert-profile-v1`，source 为 `search_index_work_items`。
- profile 复用 `search_index_work_queue_lag_profile()` 的 bounded metadata sample，派生 `pending_due_work_items`、`oldest_due_age_seconds`、`retry_pending_work_items` 和 `claimed_expired_work_items` 四类低基数 alert。
- 每个 alert 返回 `alert_name`、`severity`、`observed_value`、warning/critical threshold 和 source；顶层返回 `alert_status`、`alert_counts`、`thresholds`、`sample_coverage`、queue/result/error counts 和 `lag_summary`。
- execution policy 明确 `metadata_only=true`、`bounded_queue_sample=true`、`payload_bytes_read=false`、`search_document_write=false`、`queue_mutation=false`、`raw_urls_returned=false` 和 `derived_from_lag_profile=true`。
- limitations 明确 `bounded_search_index_work_queue_alert_profile`、`derived_from_search_index_work_queue_lag_profile`、`not_prometheus_rule_engine`、`not_notification_delivery`、`not_full_queue_scan`、`not_worker_liveness_probe`、`not_distributed_search_backend`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_search_index_work_queue_alert_profile_derives_low_cardinality_alerts_without_raw_values`、CLI parser / dispatch、route delegation / invalid thresholds、app route mount 和 documentation baseline 覆盖。

### 12.95bb 主线二/四 search index work item expired claim reclaim（迭代 95bb）

承接 durable search index work queue、lag profile 和 alert profile，本轮补上 worker claim 后进程崩溃时的 bounded queue state repair。关键边界是：这是 metadata-only expired-claim reclaim，不是 search index worker、worker process probe、后台 repair fleet、exactly-once runtime 或分布式搜索后端。

- 新增 `reclaim_expired_search_index_work_items()`、CLI `search-index-work-item-reclaim --limit 100` 和 HTTP `POST /api/search/work-item-reclaim`。
- 响应 profile 为 `search-index-work-item-expired-claim-reclaim-v1`，source 为 `search_index_work_items`。
- reclaimer bounded 扫描 `status=claimed` 且 `lease_expires_at <= now` 的 row；attempt 未耗尽时清空 claim metadata、设置 `status=pending` 和 retry delay，attempt 耗尽时清空 claim metadata 并设置 `status=failed`。
- `reclaim_profiles` 只返回 work item id、queue key hash prefix、capture kind/id、attempt/max attempts、expired lease age、reclaim result 和状态，不返回 raw URL、payload bytes 或 artifact path。
- execution policy 明确 `metadata_only=true`、`bounded_expired_claim_reclaim=true`、`payload_bytes_read=false`、`search_document_write=false`、`queue_mutation=true` 和 `raw_urls_returned=false`。
- limitations 明确 `bounded_search_index_work_item_expired_claim_reclaim`、`metadata_only_expired_claim_scan`、`payload_bytes_not_read`、`not_search_index_worker`、`not_worker_process_probe`、`not_distributed_search_backend`、`not_exactly_once_worker_runtime`、`raw_urls_not_returned`、`payload_bytes_not_returned` 和 `artifact_paths_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_reclaim_expired_search_index_work_items_resets_or_dead_letters_claims`、CLI parser / dispatch、route commit / rollback、app route mount 和 documentation baseline 覆盖。

### 12.95bc 主线二/四 background search index work item reclaim tick（迭代 95bc）

承接 95bb 的手动/API expired claim reclaim，本轮把 search index work item lease repair 接入后台维护 loop。关键边界是：这是 background metadata-only queue lease repair tick，不是 search index worker、worker process probe、后台 repair fleet、exactly-once runtime 或分布式搜索后端。

- `BackgroundMaintenanceConfig` 新增 `search_index_work_item_reclaim_interval_seconds`、`search_index_work_item_reclaim_batch_size` 和 `search_index_work_item_reclaim_retry_delay_seconds`，默认分别为 30 秒、100 和 300 秒。
- `BackgroundMaintenanceService.tick_search_index_work_item_reclaim()` 调用 `reclaim_expired_search_index_work_items(session, limit=..., retry_delay_seconds=...)`，成功后提交 session，异常回滚并记录 `last_error`。
- `start()` 会在 background maintenance enabled 时启动 `_search_index_work_item_reclaim_loop()`，按 `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS` 周期运行。
- `/health` 的 `background_maintenance` snapshot 新增 `search_index_work_item_reclaim` 子任务，暴露 tick/error/advisory lock 状态。
- 多实例部署可用 `WEBARCHIVER_BACKGROUND_MAINTENANCE_ADVISORY_LOCKS_ENABLED=true`，该 tick 使用 advisory lock key `background-maintenance:search-index-work-item-reclaim`。
- `.env.example` 和 docker compose `background-maintenance` profile 新增 `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_INTERVAL_SECONDS` / `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_BATCH_SIZE` / `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_RECLAIM_RETRY_DELAY_SECONDS`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：`test_tick_search_index_work_item_reclaim_reclaims_expired_claims_and_commits`、failure / advisory lock tests、enabled loop test、env parsing、deployment assets 和 documentation baseline 覆盖。

### 12.95bd 主线二/四 search index work item daemon bounded tick batch（迭代 95bd）

承接 durable search index work queue consumer daemon，本轮把单进程 daemon 从固定每 tick 一个 work item 推进到可配置 bounded tick 批量。关键边界是：这仍是 single-process consumer，不是 worker fleet、exactly-once runtime、distributed search backend 或 Lucene/Tantivy/OpenSearch/Vespa writer。

- `run_search_index_work_item_daemon()` 新增 `max_work_items_per_tick` 参数，默认 1，允许 1 到 100。
- CLI `search-index-work-item-daemon` 新增 `--max-work-items-per-tick`；compose profile `search-index-work-item` 新增 `WEBARCHIVER_SEARCH_INDEX_WORK_ITEM_MAX_WORK_ITEMS_PER_TICK`，默认 1。
- 每个 daemon tick 最多调用 `process_next_search_index_work_item()` N 次；每个 work item 仍使用独立 session / commit / rollback / close，遇到 idle 后结束本 tick，避免长事务吞下整条队列。
- daemon summary 新增 `max_work_items_per_tick`、`work_item_consumer_call_count_total`，execution policy 新增 `bounded_work_items_per_tick=true` 和 `max_work_items_per_tick`。
- limitations 新增 `bounded_search_index_work_items_per_tick`，同时保留 `single_process_search_index_work_item_daemon`、`single_search_index_work_item_consumer`、`not_distributed_search_backend` 和 `not_exactly_once_worker_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：parser / dispatch、bounded batch before sleep、deployment assets 和 documentation baseline 覆盖。

### 12.95be 主线二 ready queue-only default run_next（迭代 95be）

承接 ready-queue-first run_next，本轮把 runtime projection fallback 从默认路径移出。关键边界是：这只是默认执行路径收敛，不是 worker fleet、queue migration completion、failure detector、leader election 或 exactly-once claim runtime。

- `FrontierRunner` 默认 `allow_runtime_projection_fallback=False`。
- API runtime 默认构造 `FrontierRunner(allow_runtime_projection_fallback=False)`，因此 `POST /api/frontier/run-next` 只尝试 ready queue、bounded `sync_frontier_ready_queue(limit=100)` 和再次 ready queue claim；仍无可 claim row 时返回 no eligible。
- 临时旧兼容必须显式设置 `WEBARCHIVER_FRONTIER_RUN_NEXT_ALLOW_RUNTIME_PROJECTION_FALLBACK=true`，才会构造 `FrontierRunner(allow_runtime_projection_fallback=True)` 并允许 `_run_next_from_projection_fallback()`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`，把旧的“设置 false 关闭 fallback”改成“默认关闭，设置 true 才启用 legacy fallback opt-in”。
- 测试：frontier runner 默认无 fallback、显式 opt-in fallback、API runtime env parsing、documentation baseline 和 operator quickstart 覆盖。

### 12.95bf 主线二 frontier worker lease liveness profile（迭代 95bf）

承接 worker lease / worker tick runtime，本轮补上 worker/shard lease 的 bounded liveness 观察面。关键边界是：这是 metadata-only lease sample profile，不是 worker process probe、worker membership registry、auto rebalance、leader election 或 exactly-once worker runtime。

- 新增 `FrontierRunner.frontier_worker_lease_liveness_profile()`，读取 `frontier_worker_leases` bounded sample。
- 新增 HTTP `GET /api/frontier/worker-leases/liveness-profile`。
- 响应 profile 为 `kubernetes-inspired-frontier-worker-lease-liveness-profile-v1`，source 为 `frontier_worker_leases`。
- profile 汇总 `status_counts`、`liveness_counts`、`generation_counts`、`worker_hash_counts`、active / expired shard ownership 和 expiring-soon 压力。
- `lease_profiles` 只返回 `worker_id_hash_prefix`、shard/generation/status/liveness、renewed/expires time、seconds_until_expiry 和 compact worker set hash prefix，不返回 raw worker id、不读取 URL、不修改 lease。
- limitations 明确 `metadata_only_worker_lease_liveness_profile`、`bounded_worker_lease_scan`、`not_worker_process_probe`、`not_worker_membership_registry`、`not_auto_rebalance`、`not_leader_election`、`not_exactly_once_worker_runtime` 和 `raw_worker_identity_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：service profile、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bg 主线二 frontier attempt cold export manifest ledger（迭代 95bg）

承接 frontier / attempt 表冷热分层缺口，本轮补上 terminal attempt 冷导出的最小可恢复 manifest ledger。关键边界是：这是 metadata-only manifest writer，不是 Parquet writer、Iceberg commit、hot-row delete、retention enforcement 或完整 attempt history export。

- 新增 `frontier_attempt_cold_export_manifests` 表和迁移 `0056_add_frontier_attempt_cold_export_manifests`。
- 新增 `FrontierRunner.record_frontier_attempt_cold_export_manifest()`，bounded 扫描 `finished_at < cutoff_before` 的 terminal `frontier_attempts`。
- 新增 HTTP `POST /api/frontier/attempts/cold-export-manifests`。
- 响应 profile 为 `frontier-attempt-cold-export-manifest-record-v1`，ledger row 的 manifest profile 为 `frontier-attempt-cold-export-manifest-v1`。
- manifest 记录 partition key、cutoff、水位、attempt id range、status / crawl job counts、manifest digest 和 compact entries；entry 只返回 attempt id、`url_id_hash_prefix`、crawl job id、status、finished time、lease/result commit evidence presence。
- execution policy 明确 `metadata_only=true`、`bounded_terminal_attempt_scan=true`、`payload_bytes_read=false`、`raw_urls_returned=false` 和 `hot_row_delete=false`。
- limitations 明确 `bounded_frontier_attempt_cold_export_manifest`、`metadata_only_terminal_attempt_scan`、`not_parquet_writer`、`not_iceberg_commit`、`not_hot_row_delete`、`not_retention_enforcement`、`not_full_attempt_history_export`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：ORM/migration metadata、service ledger insert/reuse、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bh 主线二 frontier attempt cold export manifest background tick（迭代 95bh）

承接 terminal attempt 冷导出 manifest ledger，本轮把 manifest 记录从手动 HTTP primitive 接到后台维护 loop。关键边界是：这是周期性 metadata-only manifest recording，不是 Parquet writer、Iceberg commit、native partition detach、hot-row delete 或 retention enforcement。

- 新增 `BackgroundMaintenanceService.tick_frontier_attempt_cold_export_manifest()`，按 configured cutoff age 计算 `cutoff_before`，调用 `FrontierRunner.record_frontier_attempt_cold_export_manifest()`。
- 新增后台维护配置和 env：`WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_INTERVAL_SECONDS`、`WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_BATCH_SIZE`、`WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_MANIFEST_CUTOFF_AGE_SECONDS`。
- `/health` 暴露 `background_maintenance.frontier_attempt_cold_export_manifest`，多实例 advisory lock key 为 `background-maintenance:frontier-attempt-cold-export-manifest`。
- `.env.example` 和 compose `background-maintenance` profile 同步默认值，独立 `background-maintenance-daemon` 会复用该 tick。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`，明确仍未实现真实 cold writer / TTL / retention / hot-row 删除。
- 测试：background maintenance tick、env parsing、loop invocation、deployment assets 和 documentation baseline 覆盖。

### 12.95bi 主线二 frontier attempt cold export artifact writer（迭代 95bi）

承接 manifest ledger 和后台 manifest tick，本轮把 terminal attempt 冷导出从“只有 ledger”推进到“有可恢复对象”。关键边界是：当前写的是 compact gzip JSONL artifact，不是 Parquet writer、Iceberg commit、native partition detach、hot-row delete 或 retention enforcement。

- 新增 `FrontierRunner.export_frontier_attempt_cold_export_artifact()`，按 `manifest_id` 或 `export_key` 读取既有 `frontier_attempt_cold_export_manifests` row。
- writer 生成 `frontier-attempt-cold-export-artifact-v1` gzip JSONL：第一行 manifest header，中间为 bounded attempt entries，末行 footer。
- 新增 HTTP `POST /api/frontier/attempts/cold-export-artifacts`，响应 profile 为 `frontier-attempt-cold-export-artifact-write-v1`。
- ledger 的 `manifest_json.cold_export_artifact` 回写内部完整 storage key、storage key hash prefix、content hash、size、line/entry count、format 和 content type；响应不返回 raw storage key、不返回 raw URL、不读取网页 payload、不删除 hot row。
- limitations 明确 `compact_jsonl_gzip_cold_export_artifact`、`not_parquet_writer`、`not_iceberg_commit`、`not_hot_row_delete`、`not_retention_enforcement`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner artifact write/reuse/validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bj 主线二 frontier attempt cold export artifact background tick（迭代 95bj）

承接 gzip JSONL cold artifact writer，本轮把 pending manifest artifact 写出接入后台维护 loop。关键边界是：这是 bounded pending-ledger artifact writer，不是 Parquet writer、Iceberg commit、native partition detach、hot-row delete 或 retention enforcement。

- 新增 `FrontierRunner.export_pending_frontier_attempt_cold_export_artifacts()`，bounded 扫描 `status=manifest_recorded` 的 `frontier_attempt_cold_export_manifests` rows，并逐条调用 artifact writer。
- 新增 `BackgroundMaintenanceService.tick_frontier_attempt_cold_export_artifact()`。
- 新增 env：`WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_INTERVAL_SECONDS` 和 `WEBARCHIVER_FRONTIER_ATTEMPT_COLD_EXPORT_ARTIFACT_BATCH_SIZE`。
- `/health` 暴露 `background_maintenance.frontier_attempt_cold_export_artifact`，多实例 advisory lock key 为 `background-maintenance:frontier-attempt-cold-export-artifact`。
- `.env.example` 和 compose `background-maintenance` profile 同步默认值。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner bounded batch、background maintenance tick/env/loop、deployment assets 和 documentation baseline 覆盖。

### 12.95bk 主线二 frontier attempt cold export artifact fixity profile（迭代 95bk）

承接 cold artifact writer 和后台 writer loop，本轮补上 cold artifact 的 bounded fixity/readiness 观察面。关键边界是：这是按 ledger 内部 storage key 读取对象 bytes 的 sha256/size 校验 profile，不是 Parquet footer validator、Iceberg snapshot validator、retention enforcement 或 hot-row delete。

- 新增 `FrontierRunner.frontier_attempt_cold_export_artifact_fixity_profile()`。
- 新增 HTTP `GET /api/frontier/attempts/cold-export-artifact-fixity-profile`。
- profile bounded 扫描 `status=artifact_exported` 的 `frontier_attempt_cold_export_manifests` rows，读取 `manifest_json.cold_export_artifact.storage_key` 对应对象 bytes，计算 actual sha256/size 并与 ledger 期望值比较。
- 响应 profile 为 `frontier-attempt-cold-export-artifact-fixity-profile-v1`，返回 verification status counts、error kind counts、bytes read 和 bounded artifact profiles。
- artifact profile 只返回 storage key hash prefix、digest prefix、size bucket、manifest id、partition key 和低基数 status，不返回 raw storage key、raw URL 或 payload bytes。
- limitations 明确 `bounded_frontier_attempt_cold_export_artifact_fixity`、`payload_bytes_read`、`not_parquet_footer_validation`、`not_iceberg_snapshot_validation`、`not_hot_row_delete`、`not_retention_enforcement`、`raw_storage_keys_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner fixity verified/mismatch/truncation、route delegation、route mount 和 documentation baseline 覆盖。

### 12.95bl 主线二 frontier attempt cold export artifact fixity record（迭代 95bl）

承接 cold artifact fixity profile，本轮把校验结果写回 manifest ledger，形成后续 retention / hot-row delete gate 可引用的持久证据。关键边界是：只记录 bounded fixity evidence，不删除 hot rows、不执行 retention，不做 Parquet footer 或 Iceberg snapshot validation。

- 新增 `FrontierRunner.record_frontier_attempt_cold_export_artifact_fixity()`，bounded 扫描 `artifact_exported` / `artifact_fixity_failed` ledger。
- 新增 HTTP `POST /api/frontier/attempts/cold-export-artifact-fixity-records`。
- 每个 row 使用内部 `manifest_json.cold_export_artifact.storage_key` 读取对象 bytes，比较 sha256/size。
- 校验通过写入 `manifest_json.cold_export_artifact_fixity` 并把 ledger status 置为 `artifact_verified`；失败写入同一 evidence 并置为 `artifact_fixity_failed`。
- 响应 profile 为 `frontier-attempt-cold-export-artifact-fixity-record-batch-v1`，只返回 hash prefix、bucket 和低基数状态，不返回 raw storage key、raw URL 或 payload bytes。
- limitations 明确 `bounded_frontier_attempt_cold_export_artifact_fixity_record`、`payload_bytes_read`、`not_parquet_footer_validation`、`not_iceberg_snapshot_validation`、`not_hot_row_delete`、`not_retention_enforcement`、`raw_storage_keys_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner fixity record status mutation / validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bm 主线二 frontier attempt hot row delete candidate profile（迭代 95bm）

承接 cold artifact fixity record，本轮把“已 verified cold artifact 是否覆盖仍在热表中的 attempt rows”落成删除前 dry-run gate。关键边界是：这是 metadata-only coverage profile，不删除 hot rows、不 detach partition、不执行 retention，也不是完整 TTL executor。

- 新增 `FrontierRunner.frontier_attempt_hot_row_delete_candidate_profile()`。
- 新增 HTTP `GET /api/frontier/attempts/hot-row-delete-candidate-profile`。
- profile 只扫描 `artifact_verified` 的 `frontier_attempt_cold_export_manifests` rows，并按 manifest entry 的 attempt id 回查 hot `frontier_attempts`。
- 响应 profile 为 `frontier-attempt-hot-row-delete-candidate-profile-v1`，汇总 expected / existing / missing / status mismatch / delete candidate attempt counts 和 coverage status counts。
- manifest profile 只返回 ledger id、partition key、digest prefix、attempt id range 和计数，不返回 raw URL、不读取 payload。
- limitations 明确 `bounded_frontier_attempt_hot_row_delete_candidate_profile`、`metadata_only_hot_row_delete_dry_run`、`requires_artifact_verified_ledger_status`、`not_hot_row_delete`、`not_retention_enforcement`、`not_partition_detach`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner verified manifest coverage / validation、route delegation、route mount 和 documentation baseline 覆盖。

### 12.95bn 主线二 frontier attempt hot row delete candidate record（迭代 95bn）

承接 hot row delete candidate profile，本轮把删除前 coverage evidence 写回 manifest ledger。关键边界是：这是 delete executor 前的持久 gate evidence，不删除 hot rows、不 detach partition、不执行 retention，也不是 TTL executor。

- 新增 `FrontierRunner.record_frontier_attempt_hot_row_delete_candidates()`。
- 新增 HTTP `POST /api/frontier/attempts/hot-row-delete-candidate-records`。
- bounded 扫描 `artifact_verified` / `hot_delete_candidate_blocked` ledger，按 manifest entry 回查 hot `frontier_attempts`。
- coverage 完整时写入 `manifest_json.hot_row_delete_candidate` 并把 ledger status 置为 `hot_delete_candidate_recorded`；coverage 不完整、状态 mismatch 或空 manifest 时置为 `hot_delete_candidate_blocked`。
- 响应 profile 为 `frontier-attempt-hot-row-delete-candidate-record-batch-v1`，汇总 recorded / blocked manifest count、coverage status counts 和 delete candidate attempt count。
- limitations 明确 `bounded_frontier_attempt_hot_row_delete_candidate_record`、`metadata_only_hot_row_delete_candidate_evidence`、`requires_artifact_verified_ledger_status`、`not_hot_row_delete`、`not_retention_enforcement`、`not_partition_detach`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner candidate evidence persistence / validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bo 主线二 frontier attempt hot row delete executor（迭代 95bo）

承接 hot row delete candidate record，本轮把删除前 gate 推进到 bounded row-level delete executor。关键边界是：它只删除已经 verified cold artifact、已记录 candidate evidence 且删除前重新核对通过的 `frontier_attempts` hot rows；仍不是 native partition detach、retention scheduler、TTL daemon 或完整归档恢复校验。

- 新增 `FrontierRunner.execute_frontier_attempt_hot_row_deletes()`。
- 新增 HTTP `POST /api/frontier/attempts/hot-row-deletes`。
- executor 只扫描 `status=hot_delete_candidate_recorded` 的 `frontier_attempt_cold_export_manifests` rows。
- 删除前重新读取 `manifest_json.entries`、`manifest_json.hot_row_delete_candidate` 和 hot `frontier_attempts`，要求 candidate evidence 为 `delete_candidate`、attempt 数量一致且 status 未漂移。
- 通过时删除对应 `frontier_attempts` rows，写入 `manifest_json.hot_row_delete_execution` 并把 ledger status 置为 `hot_rows_deleted`。
- missing hot rows、status mismatch、candidate count mismatch、空 manifest 或 candidate evidence 不匹配时不会删除，ledger status 置为 `hot_delete_blocked` 并记录阻断原因。
- 响应 profile 为 `frontier-attempt-hot-row-delete-execution-batch-v1`，汇总 deleted attempt count 和 execution status counts。
- limitations 明确 `bounded_frontier_attempt_hot_row_delete_execution`、`requires_hot_delete_candidate_recorded`、`candidate_evidence_rechecked`、`not_partition_detach`、`not_retention_scheduler`、`raw_urls_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner successful delete / blocked status mismatch / validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bp 主线二 frontier attempt cold restore verification profile（迭代 95bp）

承接 hot row delete executor，本轮补上删除后冷归档恢复校验的只读 profile。关键边界是：它只验证 gzip JSONL cold artifact 是否仍能读出 attempt entry 清单，不恢复 hot rows，不执行 Parquet / Iceberg 校验，也不是完整 attempt history restore executor。

- 新增 `FrontierRunner.frontier_attempt_cold_restore_verification_profile()`。
- 新增 HTTP `GET /api/frontier/attempts/cold-restore-verification-profile`。
- profile 只扫描 `status=hot_rows_deleted` 的 `frontier_attempt_cold_export_manifests` rows。
- 使用内部 `manifest_json.cold_export_artifact.storage_key` 读取 gzip JSONL artifact bytes，校验 sha256/size。
- 解析 `attempt_entry` 行和 footer `entry_count`，并与 manifest entries 和 `hot_row_delete_execution.deleted_attempt_count` 核对。
- 响应 profile 为 `frontier-attempt-cold-restore-verification-profile-v1`，汇总 restore status counts、verified manifest count、verified attempt entry count 和 payload bytes read。
- restore profiles 只返回 storage key hash prefix、entry counts、digest prefix、size bucket 和低基数状态，不返回 raw storage key、raw URL 或 payload。
- limitations 明确 `bounded_frontier_attempt_cold_restore_verification_profile`、`compact_jsonl_gzip_restore_verification`、`payload_bytes_read`、`not_full_attempt_history_restore`、`not_parquet_footer_validation`、`not_iceberg_snapshot_validation`、`raw_storage_keys_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner restore verification / validation、route delegation、route mount 和 documentation baseline 覆盖。

### 12.95bq 主线二 frontier attempt cold restore plan（迭代 95bq）

承接 cold restore verification profile，本轮把“当前 compact artifact 是否足以完整恢复 hot `frontier_attempts`”落成机器可读 plan。关键边界是：这是 metadata-only plan，不读取 cold artifact bytes、不写 hot rows、不执行 restore；它的结论是当前 compact JSONL/Gzip 只能重放 attempt entry 摘要，不能完整恢复 `frontier_attempts`。

- 新增 `FrontierRunner.frontier_attempt_cold_restore_plan()`。
- 新增 HTTP `GET /api/frontier/attempts/cold-restore-plan`。
- profile 只扫描 `status=hot_rows_deleted` 的 manifest ledger。
- 响应 profile 为 `frontier-attempt-cold-restore-plan-v1`，`restore_model.current_artifact_format=compact_jsonl_gzip`，`restore_mode=compact_attempt_entry_replay_only`，`full_restore_ready=false`。
- `restorable_columns` 只包括 attempt id、crawl job id、status、finished time、lease/result commit presence evidence。
- `non_restorable_columns` 明确 raw URL id、topic state、完整 lease id、score、decision reason、host budget snapshot、`result_json`、error、started/created/updated timestamps 等当前 compact artifact 未覆盖字段。
- limitations 明确 `bounded_frontier_attempt_cold_restore_plan`、`compact_jsonl_gzip_restore_plan_only`、`not_restore_executor`、`not_full_attempt_history_restore` 和 `requires_full_fidelity_cold_export_before_restore`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner plan / validation、route delegation、route mount 和 documentation baseline 覆盖。

### 12.95br 主线二 frontier attempt full-fidelity cold export artifact writer（迭代 95br）

承接 cold restore plan，本轮把完整恢复所需字段写入独立 full-fidelity gzip JSONL artifact。关键边界是：这是 Parquet / Iceberg 前的 full-fidelity JSONL 中间形态，仍不是列式 writer、Iceberg commit、partition detach、retention scheduler 或 restore executor。

- 新增 `FrontierRunner.export_frontier_attempt_full_fidelity_cold_export_artifact()`。
- 新增 HTTP `POST /api/frontier/attempts/full-fidelity-cold-export-artifacts`。
- writer 只接受 `artifact_verified` / `hot_delete_candidate_blocked` ledger，并在 hot rows 删除前按 manifest entry 回查 `frontier_attempts`。
- 删除前数据一致性 gate 会检查 hot attempt row 是否缺失、status 是否与 manifest entry 不一致；缺失或 mismatch 会拒绝写出。
- artifact profile 为 `frontier-attempt-full-fidelity-cold-export-artifact-v1`，response profile 为 `frontier-attempt-full-fidelity-cold-export-artifact-write-v1`。
- full-fidelity rows 保存 `frontier_attempts` 的 id、crawl job id、URL id、topic frontier state id、lease id、priority/topic/uncertainty scores、frontier status、decision reason、host budget snapshot、`result_json`、error kind/message 和 started/finished time。
- 响应不返回 raw storage key；artifact 不保存 raw URL 字符串、不读取网页 payload。
- limitations 明确 `jsonl_gzip_full_fidelity_attempt_artifact`、`not_parquet_writer`、`not_iceberg_commit`、`not_hot_row_delete`、`not_retention_scheduler`、`raw_storage_keys_not_returned` 和 `payload_bytes_not_read`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner full-fidelity artifact write / validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bs 主线二 frontier attempt full-fidelity cold restore verification profile（迭代 95bs）

承接 full-fidelity cold export artifact writer，本轮补上读取校验和 restore-column coverage gate。关键边界是：这是 read-only verification，不写 hot rows、不执行 restore，不是 Parquet footer validation 或 Iceberg snapshot validation。

- 新增 `FrontierRunner.frontier_attempt_full_fidelity_cold_restore_verification_profile()`。
- 新增 HTTP `GET /api/frontier/attempts/full-fidelity-cold-restore-verification-profile`。
- profile bounded 扫描 `full_fidelity_artifact_exported` / `hot_delete_candidate_recorded` / `hot_rows_deleted` ledger。
- 使用内部 `full_fidelity_cold_export_artifact.storage_key` 读取 gzip JSONL artifact bytes，校验 sha256/size。
- 解析 `frontier_attempt_full_row` 和 `full_fidelity_manifest_footer.entry_count`，核对 manifest entry count、artifact entry count 和 required restore columns。
- 响应 profile 为 `frontier-attempt-full-fidelity-cold-restore-verification-profile-v1`，汇总 verification status counts、verified manifest count、verified full row count 和 payload bytes read。
- verification profiles 只返回 storage key hash prefix、row counts、digest prefix、size bucket 和低基数状态，不返回 raw storage key、raw URL 或 payload。
- 同步修正 delete candidate profile / record 的扫描状态，使 `full_fidelity_artifact_exported` ledger 仍能进入 hot-row delete candidate gate。
- limitations 明确 `bounded_frontier_attempt_full_fidelity_cold_restore_verification_profile`、`jsonl_gzip_full_fidelity_restore_verification`、`payload_bytes_read`、`not_restore_executor`、`not_parquet_footer_validation`、`not_iceberg_snapshot_validation`、`raw_storage_keys_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner full-fidelity restore verification / validation、route delegation、route mount、full-fidelity status flow 和 documentation baseline 覆盖。

### 12.95bt 主线二 frontier attempt full-fidelity restore executor（迭代 95bt）

承接 full-fidelity cold restore verification profile，本轮把删除后的 `frontier_attempts` 热行恢复推进到最小 bounded executor。关键边界是：它只恢复 full-fidelity JSONL/Gzip artifact 中的 attempt row 字段，不是 point-in-time database restore、Parquet restore executor 或 Iceberg snapshot restore。

- 新增 `FrontierRunner.restore_frontier_attempts_from_full_fidelity_cold_export()`。
- 新增 HTTP `POST /api/frontier/attempts/full-fidelity-restores`。
- executor 只扫描 `status=hot_rows_deleted` 的 `frontier_attempt_cold_export_manifests` rows，避免在 hot row 删除前误恢复。
- 使用内部 `manifest_json.full_fidelity_cold_export_artifact.storage_key` 读取 gzip JSONL artifact bytes，校验 sha256、size、artifact row count、footer entry count、attempt id 唯一性和 full row restore field shape；字段损坏会以 `invalid_full_row` 阻断并继续处理后续 manifest。
- 恢复前会查询目标 attempt id 是否已经存在；若存在 hot row，则不会写入并把 ledger 置为 `hot_restore_blocked`。
- 校验通过且 hot row 不存在时，按 artifact 中的 full-fidelity fields 重新插入 `frontier_attempts` row，并把 ledger status 置为 `hot_rows_restored`。
- 每个 manifest 写入 `manifest_json.full_fidelity_restore_execution`，响应 profile 为 `frontier-attempt-full-fidelity-restore-execution-batch-v1`，汇总 `restore_status_counts` 和 `restored_attempt_count`。
- 响应不返回 raw storage key 或 raw URL；artifact 本身仍只保存 URL id，不保存 raw URL 字符串，也不读取网页 payload。
- limitations 明确 `bounded_frontier_attempt_full_fidelity_restore_executor`、`jsonl_gzip_full_fidelity_restore_only`、`not_parquet_restore_executor`、`not_iceberg_snapshot_restore`、`not_point_in_time_database_restore`、`raw_storage_keys_not_returned` 和 `raw_urls_not_returned`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：runner restore success / existing-hot-row block / validation、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bu 主线三 useful payload cross-crawler exact signature skip（迭代 95bu）

承接 generated site crawler useful payload writer gate 的同 crawler exact signature skip，本轮把低存储量策略推进到可选跨 crawler exact normalized signature skip。关键边界是：这仍是 SHA-256 normalized payload exact match，不是 MinHash/LSH、语义近重复、schema migration、selector repair 或 crawler executor。

- 新增 migration 0057 和 ORM index `ix_generated_site_crawler_payloads_global_signature(content_signature, storage_decision, created_at)`，用于按 normalized content signature 查找任意 crawler 的 stored payload。
- `GeneratedSiteCrawlerService.record_useful_payload()` 支持 storage policy `cross_crawler_exact_signature_skip_enabled=true`。
- 开启后，writer 会在写对象前查找已有 `storage_decision=stored` 且 `content_signature` 相同的 payload；命中其它 crawler 时，新 row 记录 `storage_decision=skipped`、`decision_reason=cross_crawler_signature_match`、`near_duplicate_decision=skipped_cross_crawler_signature` 和 `duplicate_of_payload_id`，不写第二份对象。
- 若命中同 crawler payload，仍沿用 `near_duplicate_signature_match` / `skipped_exact_signature_match` 语义；未命中时记录 `unique_global_signature` 并正常写对象。
- storage contract summary 和 compact storage policy 会返回 `cross_crawler_exact_signature_skip_enabled`，便于 operator 确认该强制 gate 是否开启。
- payload storage pressure profile 把 `skipped_cross_crawler_signature` 计入 duplicate skipped pressure，但继续声明不是 MinHash/LSH 或 semantic dedupe runtime。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：writer cross-crawler duplicate skip、ORM index metadata、migration metadata 覆盖。

### 12.95bv 主线三 useful payload MinHash/LSH band index writer（迭代 95bv）

承接 useful payload cross-crawler exact signature skip 和此前 MinHash/LSH capacity / feed readiness plan，本轮把近重复索引从 plan 推进到最小 runtime writer。关键边界是：当前只为成功 stored 的 useful payload 写 compact LSH band rows，不执行 LSH query、不自动 storage skip、不删除 payload，也不是语义近重复系统。

- 新增 migration 0058 和 ORM `GeneratedSiteCrawlerPayloadLshBand` / `generated_site_crawler_payload_lsh_bands`。
- 表字段保存 `payload_id`、`site_crawler_id`、`generated_run_id`、`content_signature`、`band_index`、`band_hash`、`shingle_count`、`minhash_permutation_count`、`lsh_band_count`、`signature_digest_prefix` 和 compact `band_json`。
- 唯一约束 `uq_generated_site_crawler_payload_lsh_bands_payload_band` 防止同一 payload 的 band 重复写入。
- 索引 `ix_generated_site_crawler_payload_lsh_bands_band(band_index, band_hash, created_at)` 支撑未来全局 candidate lookup，`ix_generated_site_crawler_payload_lsh_bands_crawler_band(site_crawler_id, band_index, band_hash)` 支撑站点内 lookup，`ix_generated_site_crawler_payload_lsh_bands_payload(payload_id)` 支撑回溯。
- `GeneratedSiteCrawlerService.record_useful_payload()` 支持 storage policy `minhash_lsh_index_enabled=true`；成功 `stored` 后按 `minhash-lsh-token-shingle-v1` 写 band rows，默认 `minhash_permutation_count=32`、`lsh_band_count=8`，并要求 permutation count 可被 band count 整除。
- band writer 只使用 normalized payload 的 token shingles 和 deterministic SHA-256 MinHash，row 中不保存 raw payload、raw text、raw URL、field values 或 payload storage key。
- writer response 的 `storage_contract` 返回 `minhash_lsh_index_enabled`、`minhash_permutation_count` 和 `lsh_band_count`，并返回 `lsh_band_count` 作为本次写入 evidence。
- limitations 明确 `minhash_lsh_index_writer_only`，当前仍不是 LSH query runtime、storage-skip decision、payload deletion、semantic dedupe、crawler executor 或 repair controller。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：writer band rows、ORM table/index metadata、migration metadata 和 Alembic head 覆盖。

### 12.95bw 主线三 useful payload LSH candidate profile（迭代 95bw）

承接 95bv 的 `generated_site_crawler_payload_lsh_bands` runtime writer，本轮补上只读 bounded candidate lookup profile。关键边界是：它只基于 band collision 生成候选，不读取 payload body、不做相似度验证、不写 storage-skip decision、不删除 payload，也不是 semantic dedupe runtime。

- 新增 `GeneratedSiteCrawlerService.payload_lsh_candidate_profile()`。
- 新增 HTTP `GET /api/generated-scripts/site-crawlers/payload-lsh-candidate-profile?limit=100&site_crawler_id=41`。
- profile 为 `generated-site-crawler-payload-lsh-candidate-profile-v1`，source 为 `generated_site_crawler_payload_lsh_bands`。
- profile 读取 bounded recent `generated_site_crawler_payload_lsh_bands` rows，可按 `site_crawler_id` / `generated_run_id` 过滤。
- 对 sampled band rows 按相同 `band_index + band_hash` 做 bounded index-key bucket lookup 生成 candidate pairs，避免只读 profile 全表扫描 LSH ledger。
- 响应汇总 `candidate_band_lookup_count`、`candidate_band_lookup_limit`、`candidate_band_lookup_truncated_count`、`candidate_pair_count`、`same_crawler_candidate_pair_count`、`cross_crawler_candidate_pair_count`、`multi_band_candidate_pair_count`、`candidate_strength_counts` 和 `band_collision_counts`。
- bounded `candidate_profiles` 只返回 payload id、candidate payload id、crawler/run id、band hash prefix、content signature prefix、shingle count bucket、`shared_lsh_band_count`、`lsh_band_overlap_ratio`、`lsh_band_overlap_ratio_bucket`、`candidate_strength_bucket`、`candidate_review_status`、MinHash permutation count 和 LSH band count；不返回 payload storage key、raw payload、raw text、raw URL 或 field values。
- profile policy 明确 `candidate_generation_only=true`、`candidate_verification_evidence_only=true`、`storage_skip_decision=false`、`payload_delete_decision=false`。
- limitations 明确 `read_only_profile`、`bounded_recent_lsh_band_rows_only`、`bounded_lsh_band_key_bucket_lookups_only`、`band_collision_strength_only`、`lsh_band_overlap_evidence_only`、`not_full_lsh_index_scan`、`not_payload_body_reader`、`candidate_generation_only`、`not_similarity_verification`、`not_payload_level_similarity_verification`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 `not_semantic_dedupe_runtime`。
- 文档同步 `docs/architecture.md`、`docs/operator-quickstart.md`、`docs/schema.md` 和 `docs/maturity-gap-analysis.md`。
- 测试：service candidate profile、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bx 主线三 useful payload LSH similarity verification profile（迭代 95bx）

承接 95bw 的 bounded LSH candidate profile，本轮把候选审核推进到最小 payload-level similarity evidence。关键边界是：它会 bounded 读取外置 payload 对象来计算 normalized shingle Jaccard similarity，但不返回 payload body / storage key，不持久化 verification ledger，不写 storage-skip decision，不删除 payload，也不是 embedding 或 semantic dedupe runtime。

- 新增 `GeneratedSiteCrawlerService.payload_lsh_similarity_verification_profile()`。
- 新增 HTTP `GET /api/generated-scripts/site-crawlers/payload-lsh-similarity-verification-profile?limit=20&site_crawler_id=41&max_payload_bytes=262144`。
- profile 为 `generated-site-crawler-payload-lsh-similarity-verification-profile-v1`，source 为 `generated_site_crawler_payload_lsh_bands_and_external_payload_objects`。
- profile 先复用 bounded LSH candidate profile，再按 payload id 回查 `generated_site_crawler_payloads`，只读取 `storage_decision=stored`、存在 `payload_storage_key` 且 `payload_size_bytes <= max_payload_bytes` 的外置 payload 对象。
- 响应汇总 `verified_candidate_pair_count`、`payload_read_count`、`payload_read_bytes`、`verification_status_counts`、`similarity_bucket_counts` 和 `candidate_source`。
- bounded `candidate_profiles` 只返回 payload id、candidate payload id、crawler id、digest prefix、size bucket、LSH evidence、`similarity_score`、`similarity_bucket` 和 `verification_status`；不返回 payload storage key、payload body、raw URL、raw text 或 field values。
- profile policy 明确 `candidate_verification_evidence_only=true`、`reads_payload_body=true`、`returns_payload_body=false`、`returns_payload_storage_key=false`、`storage_skip_decision=false`、`payload_delete_decision=false`。
- limitations 明确 `bounded_lsh_candidate_pairs_only`、`bounded_external_payload_reads_only`、`payload_storage_key_not_returned`、`payload_body_not_returned`、`normalized_shingle_jaccard_only`、`not_semantic_similarity`、`not_embedding_similarity`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 `not_semantic_dedupe_runtime`。
- 测试：service similarity verification、large payload skip、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95by 主线三 useful payload similarity verification ledger（迭代 95by）

承接 95bx 的只读 payload-level similarity evidence，本轮把 bounded verification evidence 写入 compact ledger。关键边界是：ledger 只持久化 payload pair、分数、状态和 compact evidence，不保存 payload body / storage key，不写 storage-skip decision，不删除 payload，也不是 semantic dedupe runtime。

- 新增 migration 0059 和 ORM `GeneratedSiteCrawlerPayloadSimilarityVerification` / `generated_site_crawler_payload_similarity_verifications`。
- 新增 `GeneratedSiteCrawlerService.record_payload_lsh_similarity_verifications()`。
- 新增 HTTP `POST /api/generated-scripts/site-crawlers/payload-lsh-similarity-verifications?limit=20&site_crawler_id=41&max_payload_bytes=262144`。
- ledger profile 为 `generated-site-crawler-payload-lsh-similarity-verification-ledger-v1`，source 为 `generated_site_crawler_payload_similarity_verifications`。
- 记录前会执行 bounded similarity verification profile；每条 ledger row 保存 payload id、candidate payload id、crawler ids、source profile、verification status、similarity score / bucket、shared LSH band count、band-overlap ratio、`max_payload_bytes`、payload read bytes 和 compact `evidence_json`。
- `verification_key` 由 payload pair + source profile + max bytes 派生；唯一约束 `uq_generated_site_crawler_payload_similarity_verifications_key` 防止重复记录同一 verification evidence。
- 索引 `ix_generated_site_crawler_payload_similarity_verifications_payload`、`ix_generated_site_crawler_payload_similarity_verifications_candidate` 和 `ix_generated_site_crawler_payload_similarity_verifications_status` 支撑按 payload 和 verification status 复盘。
- limitations 明确 `bounded_similarity_verification_ledger_write`、`candidate_verification_evidence_only`、`payload_storage_key_not_returned`、`payload_body_not_returned`、`not_storage_skip_decision`、`not_payload_delete_decision` 和 `not_semantic_dedupe_runtime`。
- 测试：DB table/index/migration metadata、service ledger write/idempotency、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95bz 主线三 useful payload similarity storage gate preview（迭代 95bz）

承接 95by 的 compact verification ledger，本轮补上正式 storage policy gate 之前的 dry-run preview。关键边界是：它只读取 ledger 并生成 would-skip evidence，不修改 payload row、不写 storage decision、不删除对象。

- 新增 `GeneratedSiteCrawlerService.payload_similarity_storage_gate_preview()`。
- 新增 HTTP `GET /api/generated-scripts/site-crawlers/payload-similarity-storage-gate-preview?limit=20&site_crawler_id=41&min_similarity_score=0.9`。
- profile 为 `generated-site-crawler-payload-similarity-storage-gate-preview-v1`，source 为 `generated_site_crawler_payload_similarity_verifications`。
- profile 只扫描 bounded recent verification rows，可按 `site_crawler_id` 过滤，并筛选 `verified_high_similarity` / `verified_likely_similarity` 且 `similarity_score >= min_similarity_score` 的 rows。
- bounded candidate profiles 只返回 verification id/key prefix、`would_skip_payload_id`、`duplicate_of_payload_id`、crawler ids、verification status、similarity score / bucket、shared band count 和 band-overlap ratio；不返回 payload storage key、payload body、raw URL 或 raw text。
- gate policy 明确 `preview_only=true`、`storage_skip_decision=false`、`payload_delete_decision=false`、`requires_explicit_storage_policy_gate=true`。
- limitations 明确 `dry_run_only`、`bounded_similarity_verification_rows_only`、`not_payload_writer_gate`、`not_storage_skip_decision`、`not_payload_delete_decision`、`payload_storage_key_not_returned` 和 `payload_body_not_returned`。
- 测试：service preview、route delegation/error、route mount 和 documentation baseline 覆盖。

### 12.95ca 主线三 useful payload similarity storage skip writer gate（迭代 95ca）

承接 95bz 的 dry-run gate preview，本轮把 same-crawler similarity skip 接入 useful payload writer 的显式 storage policy gate。关键边界是：只有站点 policy 同时开启 `minhash_lsh_index_enabled=true` 和 `similarity_storage_skip_enabled=true` 时生效；它不做跨 crawler similarity skip、不删除已有 payload、不返回 payload storage key 或 payload body，也不是 semantic dedupe runtime。

- `GeneratedSiteCrawlerService.record_useful_payload()` 在写对象前会计算新 payload 的 MinHash/LSH band hashes。
- writer 会按同 crawler 既有 `generated_site_crawler_payload_lsh_bands` 做 bounded candidate lookup，最多检查 `similarity_storage_skip_candidate_limit` 个候选 payload。
- 对候选 stored payload，writer 会读取外置 payload 对象并计算 normalized token-shingle Jaccard similarity。
- 若 `similarity_score >= similarity_storage_skip_min_score`，新 row 写为 `storage_decision=skipped`、`decision_reason=verified_similarity_match`、`near_duplicate_decision=skipped_verified_similarity`，并设置 `duplicate_of_payload_id`。
- compact provenance 会记录 `similarity_storage_gate.profile=generated-site-crawler-payload-similarity-storage-gate-write-evidence-v1`、duplicate payload id、similarity score / bucket、shared LSH band count、阈值和 `payload_storage_key_returned=false` / `payload_body_returned=false`。
- skipped row 不写新 `payload_storage_key`，不会写新 LSH band rows，也不会删除已有对象。
- `storage_policy_json` / storage contract summary 会记录 `similarity_storage_skip_enabled`、`similarity_storage_skip_min_score` 和 `similarity_storage_skip_candidate_limit`。
- 测试覆盖 writer gate 命中后不写对象、写 duplicate pointer、写 compact provenance，并回归 exact signature skip 不被覆盖。

### 12.95cb 主线三 cross-crawler useful payload similarity storage skip gate（迭代 95cb）

承接 95ca 的 same-crawler write-time similarity gate，本轮把跨 crawler 候选范围做成显式二级开关。关键边界是：`similarity_storage_skip_enabled=true` 仍是总开关；只有再设置 `cross_crawler_similarity_storage_skip_enabled=true` 时，writer 才会把 LSH band lookup 从同 crawler 扩展到全局 candidate rows。它不改变 exact signature gate，不删除旧 payload，不返回 payload storage key 或 payload body，也不是 semantic / embedding dedupe runtime。

- `storage_policy_json` / storage contract summary 新增 `cross_crawler_similarity_storage_skip_enabled`。
- policy normalization 要求 `cross_crawler_similarity_storage_skip_enabled=true` 必须同时启用 `similarity_storage_skip_enabled=true`，而 similarity skip 本身仍要求 `minhash_lsh_index_enabled=true`。
- `GeneratedSiteCrawlerService.record_useful_payload()` 的 write-time LSH candidate lookup 默认保留同 crawler scope；开启 cross flag 后不再按 `site_crawler_id` 过滤 band rows。
- 命中同 crawler 候选时仍写 `decision_reason=verified_similarity_match` / `near_duplicate_decision=skipped_verified_similarity`。
- 命中其它 crawler 候选时写 `decision_reason=cross_crawler_similarity_match` / `near_duplicate_decision=skipped_cross_crawler_similarity`，并设置 `duplicate_of_payload_id`。
- compact provenance 的 `similarity_storage_gate` 记录 `candidate_scope=cross_crawler`、`duplicate_site_crawler_id`、`cross_crawler_similarity_storage_skip_enabled=true`、similarity score / bucket 和 shared LSH band count；不记录 payload storage key、payload body、raw URL 或 raw text。
- 测试覆盖跨 crawler similarity gate 命中后不写对象、写 duplicate pointer、写 cross-crawler decision 和 compact provenance。

### 12.95cc 主线三 useful payload field evidence minimization gate（迭代 95cc）

承接 single-primary / similarity storage gates，本轮把 AI useful payload writer 的 provenance 边界收紧到字段级证据最小化。关键边界是：payload body 仍只进对象存储，数据库 provenance 不允许 raw payload、raw text 或 raw field value；字段证据只保留 compact review / quality buckets。

- `GeneratedSiteCrawlerService.record_useful_payload()` 的 provenance normalization 会拒绝顶层或嵌套的 raw payload / raw text / raw field value 键。
- 当 provenance 提交 `field_evidence`、`field_quality_evidence` 或 `extracted_field_evidence` 时，writer 会压缩为 `generated-site-crawler-field-evidence-minimized-v1`。
- 字段 profile 只保留 field name、field name hash prefix、presence / non-empty、confidence bucket、evidence source bucket、value length bucket、value digest prefix 和 `raw_value_returned=false`。
- compact evidence 不保存 raw field value、raw text、raw HTML、payload storage key 或 payload body；`raw_field_values_returned=false` / `raw_text_returned=false` 进入 profile。
- 该能力是 writer-side evidence minimization，不是字段级相似 dedupe、schema migration、selector repair、semantic dedupe 或 training data export。
- 测试覆盖 raw field value 被压缩为 digest / bucket、嵌套 raw field value provenance 被拒绝，以及 existing writer gates 不回归。

### 12.95cd 主线一/三 unified payload contract metadata audit profile（迭代 95cd）

承接 95cc 的 useful payload writer gate，本轮补上统一 payload contract 的 metadata-only 审计面。关键边界是：它只扫描 GET/POST artifact metadata 和 generated useful payload ledger，不读取 payload bytes，不返回 storage path / payload key，也不执行统一 writer gate。

- 新增 `artifact_payload_contract_profile()`。
- 新增 HTTP `GET /api/captures/artifact-payload-contract-profile?limit=100`。
- profile 为 `webarchiver-unified-payload-contract-profile-v1`。
- GET artifact 期望 `payload_kind=raw_response_body`、`payload_role=primary`、`payload_storage_backend=artifact_storage`、`payload_hash_algorithm=sha256`。
- POST artifact 期望 `payload_kind=raw_request_body`、`payload_role=request_evidence`、`payload_storage_backend=artifact_storage`、`payload_hash_algorithm=sha256`。
- generated useful payload 期望 primary / artifact_storage / sha256，且 `storage_decision=stored` 时必须有 payload key。
- 响应汇总 source / payload kind / payload role / backend / hash algorithm counts、`finding_counts`、contract status 和 bounded row profiles。
- row profiles 只返回 storage key hash prefix、digest prefix、size bucket 和低基数字段，不返回 storage path、payload storage key、raw URL 或 payload bytes。
- `ungated_payload_type_gaps` 显式记录 `screenshot_artifacts_not_in_unified_writer_gate`、`warc_wacz_exports_not_in_unified_writer_gate` 和 `browser_trace_artifacts_not_in_unified_writer_gate`。
- limitations 明确 `metadata_only_payload_contract_profile`、`bounded_row_profiles_only`、`not_unified_payload_writer_gate`、`not_storage_policy_enforcement`、`payload_storage_key_not_returned` 和 `screenshot_warc_wacz_trace_gaps_only`。
- 测试覆盖 service profile、route delegation 和 route mount。

### 12.95ce 主线一/三 unified payload contract storage-audit CLI（迭代 95ce）

承接 95cd 的 HTTP 审计面，本轮把同一 metadata-only contract profile 暴露给 operator CLI。关键边界不变：CLI 只读 DB metadata，不读取 payload bytes，不返回 storage path / payload key，也不执行统一 writer gate 或删除。

- 新增 `storage-audit --payload-contract-profile --limit 100`，调用 `artifact_payload_contract_profile()` 并输出 `webarchiver-unified-payload-contract-profile-v1`。
- CLI mode 与 `--delete`、`--deletion-plan`、`--reference-profile`、`--missing-reference-profile`、`--immutable-write-policy-audit`、`--inventory-audit-plan`、`--ocfl-lifecycle-plan`、`--backend-capability-profile`、`--object-lock-verification-profile`、`--approve-plan` 和 `--approval-status` 互斥。
- operator 文档、schema 文档、architecture 文档和 maturity gap 文档同步说明 HTTP / CLI 复用同一只读 profile。
- 测试覆盖 `test_parser_includes_storage_payload_contract_profile_mode`、`test_main_storage_audit_payload_contract_profile_prints_report_and_closes_session` 和 delete mode rejection。

### 12.95cf 主线三 useful payload field similarity candidate profile（迭代 95cf）

承接 95cc 的 field evidence minimization，本轮把字段级证据推进到只读相似候选发现。关键边界是：只使用已经最小化的 field hash / value digest evidence，不读取 payload body，不返回 raw field value，也不写 storage skip decision。

- 新增 `GeneratedSiteCrawlerService.payload_field_similarity_candidate_profile()`。
- 新增 HTTP `GET /api/generated-scripts/site-crawlers/payload-field-similarity-candidate-profile?limit=100&site_crawler_id=...`。
- profile 为 `generated-site-crawler-payload-field-similarity-candidate-profile-v1`，source 为 `generated_site_crawler_payloads_minimized_field_evidence`。
- bounded 扫描 recent `generated_site_crawler_payloads.provenance_json` 中的 `generated-site-crawler-field-evidence-minimized-v1`，只读取 field name hash prefix、value digest prefix、confidence bucket、source bucket 和 value length bucket。
- 按相同 field hash + value digest 生成 same-crawler / cross-crawler candidate pairs，输出 shared field digest count、strength bucket 和 bounded shared field evidence。
- policy 明确 `candidate_generation_only=true`、`reads_payload_body=false`、`returns_payload_storage_key=false`、`returns_raw_field_value=false`、`storage_skip_decision=false` 和 `payload_delete_decision=false`。
- limitations 明确 `minimized_field_evidence_only`、`field_value_digest_prefix_match_only`、`not_payload_body_reader`、`not_semantic_similarity`、`not_embedding_similarity`、`not_payload_writer_gate` 和 `not_storage_skip_decision`。
- 文档同步 `docs/architecture.md`、`docs/schema.md`、`docs/operator-quickstart.md` 和 `docs/maturity-gap-analysis.md`。
- 测试覆盖 service profile、route delegation / 400、route mount 和 documentation baseline。

### 12.95cg 主线三 useful payload field similarity storage gate preview（迭代 95cg）

承接 95cf 的字段级候选 profile，本轮把 field digest candidate 进一步推进到 dry-run would-skip 审核面。关键边界是：它仍不写 payload writer decision、不删除对象、不读取 payload body、不返回 raw field value。

- 新增 `GeneratedSiteCrawlerService.payload_field_similarity_storage_gate_preview()`。
- 新增 HTTP `GET /api/generated-scripts/site-crawlers/payload-field-similarity-storage-gate-preview?limit=100&site_crawler_id=...&min_shared_field_digest_count=2`。
- profile 为 `generated-site-crawler-payload-field-similarity-storage-gate-preview-v1`，复用 `generated-site-crawler-payload-field-similarity-candidate-profile-v1` 的 bounded candidate evidence。
- 默认只预览 same-crawler candidate；显式 `include_cross_crawler=true` 后才把跨 crawler candidate 纳入 would-skip preview。
- 通过 `min_shared_field_digest_count` 过滤候选，把较新的 payload id 标为 `would_skip_payload_id`，较旧 payload id 标为 `duplicate_of_payload_id`。
- 响应汇总 sampled candidate pair count、would-skip payload count、below-threshold count、skipped cross-crawler count、field similarity strength counts 和 bounded candidate profiles。
- gate policy 明确 `preview_only=true`、`storage_skip_decision=false`、`payload_delete_decision=false`、`requires_explicit_storage_policy_gate=true`、`reads_payload_body=false`、`returns_payload_storage_key=false` 和 `returns_raw_field_value=false`。
- limitations 明确 `dry_run_only`、`bounded_field_similarity_candidate_pairs_only`、`minimized_field_evidence_only`、`field_value_digest_prefix_match_only`、`not_payload_writer_gate`、`not_storage_skip_decision` 和 `not_payload_delete_decision`。
- 文档同步 `docs/architecture.md`、`docs/schema.md`、`docs/operator-quickstart.md` 和 `docs/maturity-gap-analysis.md`。
- 测试覆盖 service preview、route delegation / 400、route mount 和 documentation baseline。

### 12.95ch 主线三 useful payload field similarity storage skip writer gate（迭代 95ch）

承接 95cg 的字段级 dry-run preview，本轮把 minimized field digest candidate 接入 useful payload writer 的显式 storage policy gate。关键边界是：默认不启用；只有站点 policy 显式设置 `field_similarity_storage_skip_enabled=true` 时生效，跨 crawler 还必须额外设置 `cross_crawler_field_similarity_storage_skip_enabled=true`。它不读取 payload body、不返回 payload storage key 或 raw field value、不删除已有 payload，也不是 semantic / embedding field similarity runtime。

- `GeneratedSiteCrawlerService.record_useful_payload()` 会在 exact signature、source primary 和 LSH similarity gates 之后、对象写入之前执行字段 digest write-time gate。
- 同 crawler 命中时写 `storage_decision=skipped`、`decision_reason=field_similarity_match`、`near_duplicate_decision=skipped_field_similarity` 和 `duplicate_of_payload_id`。
- 跨 crawler 命中时写 `decision_reason=cross_crawler_field_similarity_match`、`near_duplicate_decision=skipped_cross_crawler_field_similarity`，并在 compact evidence 中记录 `candidate_scope=cross_crawler`。
- compact provenance 写入 `field_similarity_storage_gate.profile=generated-site-crawler-payload-field-similarity-storage-gate-write-evidence-v1`，只记录 shared field digest count、threshold、strength bucket、policy flags、duplicate ids 和 bounded shared field evidence。
- storage policy / contract summary 会返回 `field_similarity_storage_skip_enabled`、`cross_crawler_field_similarity_storage_skip_enabled`、`field_similarity_storage_skip_min_shared_fields` 和 `field_similarity_storage_skip_candidate_limit`。
- evidence 明确 `payload_storage_key_returned=false`、`payload_body_returned=false`、`raw_field_values_returned=false`，防止字段相似 gate 重新引入 raw payload 或 raw field value。

### 12.95ci 主线三 useful payload search indexing（迭代 95ci）

承接 maturity gap 中“AI useful payload provenance 还没有接入 search indexing”的缺口，本轮把 stored generated useful payload 接入现有 `capture_search_documents` / `search_index_work_items`。关键边界是：搜索索引只读取 bounded 外置 payload preview，不把完整 useful payload body 或 raw provenance field value 内联进数据库；它仍不是 Lucene/Tantivy/OpenSearch runtime，也不是 WARC/WACZ export。

- 新增 `GENERATED_SITE_PAYLOAD_SEARCH_KIND=site_payload`，`CaptureSearchDocument.capture_kind=site_payload`、`capture_id=generated_site_crawler_payloads.id`。
- `rebuild_generated_site_crawler_payload_search_documents()` 可 bounded 刷新 stored generated useful payload 的 search documents，返回 `generated-site-crawler-useful-payload-search-index-refresh-v1`。
- `search-index-enqueue --capture-kind site_payload --capture-id ...` 现在可把单个 useful payload 加入 `search_index_work_items`；`process_next_search_index_work_item()` 会 claim 并索引该 payload。
- `enqueue_missing_capture_search_index_work_items()` 的 coverage repair candidates 现在包含 GET/POST capture 和 stored `site_payload`。
- `site_payload` document 会索引 bounded useful payload preview、schema/selector version、storage decision 和 `field_evidence_summary.profile=generated-site-crawler-field-evidence-search-summary-v1`；该 summary 只包含 field names / evidence source buckets，并声明 `raw_field_values_indexed=false`。
- limitations 新增 `postgres_fts_capture_and_useful_payload_search_documents_only`，保留 `postgres_fts_capture_search_documents_only` 兼容旧文档基线。

## 13. 第三轮本会话执行小结

本会话（2026-05-20）从用户 `/goal` 启动，在 9 个 sub-agent 任务（4 并行审计 + 5 串行写 doc / 实现 / 测试）后完成 13 个迭代 + 13 个新外部项目研究 + memory 持久化；后续迭代继续沿同一目标追加小步实现和回归验证。

| # | 迭代 | 主线 | 文件 |
|---|------|------|------|
| 1 | PSL-aware apex extraction | 2 | `scheduler/url_identity.py`, `domains.py` |
| 2 | SELECT FOR UPDATE SKIP LOCKED 原子 claim | 2 | `application/frontier.py` |
| 3 | AI repair re-ask loop (`generate_spec`) | 3 | `ai/providers/claude.py` |
| 4 | Background lifespan 守护 + lease reclaim + ready queue sync | 2 | `api/background_maintenance.py`, `api/app.py` |
| 5 | Per-field extraction validation 接入 trial | 3 | `ai/providers/claude.py` |
| 6 | Schema failures 触发 `needs_review` | 3 | `ai/providers/claude.py` |
| 7 | Browser escalation advisory | 3 | `application/generated_workflow.py` |
| 8 | Schema validation field summary 接入 scorecard | 3 | `application/generated_runs.py` |
| 9 | `generate_spec` accepts `previous_evaluation_failures` | 3 | `ai/providers/claude.py` |
| 10 | `build_evaluation_repair_feedback` + workflow 暴露 | 3 | `application/generated_workflow.py` |
| 11 | workflow-level evaluation repair cycle | 3 | `application/generated_workflow.py`, `api/routes_generated_scripts.py` |
| 12 | repair attempt summary 进入 run scorecard | 3 | `application/generated_workflow.py`, `application/generated_runs.py` |
| 13 | browser escalation summary 进入 run scorecard | 3 | `application/generated_workflow.py`, `application/generated_runs.py`, `api/routes_generated_scripts.py` |

新外部项目研究（13 份新 README）：`pgmq/`、`citus/`、`timescaledb/`、`pgvector/`、`surt/`、`tldextract/`、`dramatiq/`、`nats-jetstream/`、`ray/`、`faust-streaming/`、`markitdown/`、`txtai/`、`colbert/`。

主要剩余高杠杆迭代候选：

- content-addressed payload lifecycle hardening（主线 1，承接基础 artifact content-addressed store、持久 payload digest index 和 export-layer revisit writer）
- 把 ready-queue-first run_next 的请求路径 bounded sync / projection fallback 收敛为后台维护 + worker ownership + idempotent result commit（主线 2）
- prompt caching 接入（主线 3，cost 控制）
- multi-capture WACZ builder（主线 1，bulk export）
- pending response body 外置对象运行时落地：zstd/brotli object write + replay read fallback（主线 1，存储 + WAL）

剩余 follow-up：

- 当前是 advisory 输出；下一轮可以在 reviewer approval 后自动 trigger 一次 `use_generated_spec=True, runtime_mode=selective_render` 的 trial rerun，但这需要 runtime capability grant 政策与 trial quota 协同。

### 12.10 第三轮下一迭代候选（剩余）

按独立性 + leverage 排序：

1. **content-addressed payload lifecycle hardening**（主线 1，独立）：artifact payload 已按 digest-addressed key 和 `(content_hash, size_bytes)` row 复用，持久 digest lookup 已可在 capture commit 后记录 compact payload identity，export-layer writer 已可在 digest/length 命中较早 capture 时输出 `WARC-Type: revisit`。下一步是补齐引用计数/删除安全、跨 backend immutable write policy 和对象生命周期审计，让 runtime artifact 保存、WARC export 和后续 replay lookup 的边界更清楚。
2. **ready-queue-first run_next 后续硬化**（主线 2）：默认 `/api/frontier/run-next` 已改为 ready queue 优先，后台维护已周期性补热 ready queue；`POST /api/frontier/worker-tick` 已提供同步 worker tick 入口。下一步把请求路径里的 bounded sync / projection fallback 逐步收敛为异常兜底，并把常驻 worker daemon、claim loop、worker lease ownership、leader election 和 idempotent result commit 做实。
3. **SimHash near-duplicate skip storage**（主线 1，独立）：在 capture commit 时按 simhash hamming distance 跳过 near-duplicate 正文存储，并写入 lineage。

### 12.74td.2 Payload quality runbook profile

- 新增 `GeneratedSiteCrawlerService.payload_quality_runbook_profile()` / `GET /api/generated-scripts/site-crawlers/payload-quality-runbook-profile`。
- 该 profile 复用 bounded `payload_quality_alert_profile()`，把低基数 alert 映射为 operator actions、operator steps、相关 API 指针和 `automation_policy.auto_remediation=false`。
- 响应不读取 payload body、不返回 `payload_storage_key`、不写 alert row、不投递通知、不修改 storage policy 或 selector。
- limitations 明确 `metadata_only_runbook_profile`、`not_prometheus_rule_engine`、`not_notification_delivery`、`not_on_call_rotation` 和 `not_auto_repair_controller`。
- 测试：`test_payload_quality_runbook_profile_maps_alerts_to_operator_guidance_without_payload_keys`、`test_list_generated_site_crawler_payload_quality_runbook_profile_route_delegates_filters` 和 route mount baseline。

### 12.74td.3 Payload quality Prometheus metrics snapshot

- 新增 `GeneratedSiteCrawlerService.payload_quality_prometheus_metrics()` / `GET /api/generated-scripts/site-crawlers/payload-quality-prometheus-metrics`。
- 该 profile 复用 payload quality runbook，把 runbook status、sampled payload count、recommended action count、alert severity counts 和 action severity counts 渲染为 Prometheus text 0.0.4 的低基数 gauges。
- 响应不读取 payload body、不返回 `payload_storage_key`、不写 alert row、不投递通知、不导出 OpenTelemetry。
- limitations 明确 `minimal_prometheus_text_snapshot`、`low_cardinality_metrics_only`、`not_prometheus_rule_engine`、`not_opentelemetry_exporter`、`not_notification_delivery` 和 `not_auto_repair_controller`。
- 测试：`test_payload_quality_prometheus_metrics_renders_low_cardinality_snapshot_without_payload_keys`、`test_list_generated_site_crawler_payload_quality_prometheus_metrics_route_delegates_filters` 和 route mount baseline。

### 12.74td.4 Payload quality Prometheus alert rule template

- 新增 `GeneratedSiteCrawlerService.payload_quality_prometheus_alert_rules()` / `GET /api/generated-scripts/site-crawlers/payload-quality-prometheus-alert-rules`。
- 该 profile 不读取数据库，只输出 Prometheus YAML rule template；规则只引用 payload quality metrics snapshot 的低基数 metric，并把 runbook annotation 指向 payload quality runbook profile。
- 响应不执行 Prometheus rule、不投递 Alertmanager、不写 alert row、不读取 payload body。
- limitations 明确 `payload_quality_prometheus_alert_rule_template`、`not_prometheus_rule_engine`、`not_alertmanager_delivery`、`not_notification_delivery`、`not_opentelemetry_exporter` 和 `not_auto_repair_controller`。
- 测试：`test_payload_quality_prometheus_alert_rules_template_references_metrics_and_runbook`、`test_list_generated_site_crawler_payload_quality_prometheus_alert_rules_route_delegates` 和 route mount baseline。

### 12.74td.5 Payload quality webhook payload preview

- 新增 `GeneratedSiteCrawlerService.payload_quality_webhook_payload_profile()` / `GET /api/generated-scripts/site-crawlers/payload-quality-webhook-payload-profile`。
- 该 profile 复用 payload quality runbook，输出 `generated-site-crawler-payload-quality-webhook-payload-v1` low-cardinality notification payload preview 和 `delivery_recommended`。
- payload 只含 alert status、min status、sample count、action counts、compact recommended actions、runbook/metrics 指针和 explicit delivery flags；不含 payload key、raw URL、raw field value、webhook URL 或 payload body。
- route 不接收 webhook URL、不发送 HTTP 请求、不写 notification ledger；外部通知系统可拉取该 contract 后自行投递。
- limitations 明确 `low_cardinality_notification_payload`、`payload_preview_only`、`not_webhook_sender`、`not_notification_retry_queue`、`not_delivery_ledger`、`not_secret_manager` 和 `not_notification_delivery`。
- 测试：`test_payload_quality_webhook_payload_profile_builds_low_cardinality_payload_without_delivery`、`test_list_generated_site_crawler_payload_quality_webhook_payload_profile_route_delegates_filters` 和 route mount baseline。

### 12.74td.6 Payload quality alert notification queue ledger

- 新增迁移 0087 `generated_site_crawler_payload_quality_alert_notifications`。
- 新增 `GeneratedSiteCrawlerService.enqueue_payload_quality_alert_notification()` / `POST /api/generated-scripts/site-crawlers/payload-quality-alert-notifications-enqueue`，在 payload quality alert 达到 `min_status` 时写 pending notification row。
- 新增 `GeneratedSiteCrawlerService.payload_quality_alert_notification_queue_profile()` / `GET /api/generated-scripts/site-crawlers/payload-quality-alert-notification-queue-profile`，bounded 查看 notification queue metadata。
- row 只保存 notification key、target key、可选 target endpoint hash prefix、status / min status / alert status、attempt/retry timestamps、低基数 payload JSON 和 delivery metadata；不保存 raw webhook URL、payload body、raw URL、field value 或 payload key。
- 当前只做 durable queue handoff / delivery ledger skeleton，不发送 webhook、不做 deliver-next、不做 secret manager 或 on-call 编排。
- 测试：`test_payload_quality_alert_notification_enqueue_writes_low_cardinality_queue_row`、`test_payload_quality_alert_notification_queue_profile_summarizes_without_webhook_url`、DB model/migration metadata 和 route delegation。

### 12.74td.7 Payload quality notification delivery result record

- 新增 `GeneratedSiteCrawlerService.record_payload_quality_alert_notification_delivery_result()` / `POST /api/generated-scripts/site-crawlers/payload-quality-alert-notifications/{notification_id}/delivery-result`。
- 该入口只记录外部通知系统已经执行后的 `sent` / `retry_scheduled` / `failed` 结果，更新 attempt count、last attempt、HTTP status/error kind、delivered_at 或 next_attempt_at。
- `delivery_json.last_delivery_result` 只保存结果、可选 HTTP status/error kind、retry delay、recorded_at 和 explicit `notification_delivery_performed_by_endpoint=false`；不接收、不保存、不返回 raw webhook URL，也不发送 HTTP 请求。
- limitations 明确 `external_delivery_result_record_only`、`not_webhook_sender`、`not_secret_manager`、`not_alertmanager_delivery` 和 `not_on_call_rotation`。
- 测试：`test_payload_quality_alert_notification_delivery_result_records_sent_without_sending`、`test_payload_quality_alert_notification_delivery_result_schedules_retry`、route delegation 和 route mount baseline。

### 12.74td.8 Payload quality notification claim-next handoff

- 新增迁移 0088，为 `generated_site_crawler_payload_quality_alert_notifications` 增加 `claimed_by`、`claimed_by_hash_prefix`、`claim_token_hash`、`claim_token_hash_prefix`、`claimed_at` 和 `lease_expires_at`。
- 新增 `GeneratedSiteCrawlerService.claim_next_payload_quality_alert_notification()` / `POST /api/generated-scripts/site-crawlers/payload-quality-alert-notification-claim-next`。
- claim-next 只领取一个到期 pending notification，返回一次性 raw claim token；DB 只保存 token hash / prefix 和 worker hash prefix。
- 已 claimed notification 的 delivery-result 回写会校验 worker hash、claim token hash 和未过期 lease，成功回写后清理 claim metadata。
- 响应只返回低基数 notification payload、target key/hash prefix 和 claim metadata；不保存/返回 raw webhook URL，不发送 HTTP 请求，不读取 payload body。
- limitations 明确 `payload_quality_alert_notification_claim_next`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`external_notification_delivery_worker_handoff_only` 和 `not_webhook_sender`。
- 测试：`test_payload_quality_alert_notification_claim_next_returns_token_once_without_webhook_url`、`test_payload_quality_alert_notification_delivery_result_requires_claim_token_for_claimed_row`、route delegation、route mount baseline 和 0088 migration metadata。

### 12.74td.9 Payload quality notification expired claim reclaim

- 新增 `GeneratedSiteCrawlerService.reclaim_expired_payload_quality_alert_notification_claims()` / `POST /api/generated-scripts/site-crawlers/payload-quality-alert-notification-reclaim-expired`。
- 该入口 bounded 扫描 lease 过期的 claimed notification，清理 worker / claim token hash metadata；未耗尽 claim attempts 的 row 回到 pending 并设置下一次尝试时间，耗尽后标记 failed。
- `delivery_json.last_expired_claim_reclaim` 只保存 reclaim result、claim attempt count、max attempts、previous worker/token hash prefix 和时间戳；不返回 raw claim token、不保存/返回 raw webhook URL、不发送 HTTP 请求。
- limitations 明确 `payload_quality_alert_notification_expired_claim_reclaim`、`bounded_expired_claim_reclaim`、`claim_token_hash_only_cleared`、`not_webhook_sender` 和 `not_secret_manager`。
- 测试：`test_payload_quality_alert_notification_reclaim_expired_claims_requeues_without_token`、`test_payload_quality_alert_notification_reclaim_expired_claims_marks_failed_after_max_claims`、route delegation 和 route mount baseline。

### 12.74td.10 Payload quality notification reclaim background tick

- 新增 `BackgroundMaintenanceService.tick_generated_payload_quality_notification_reclaim()`，按配置周期调用 `GeneratedSiteCrawlerService.reclaim_expired_payload_quality_alert_notification_claims()`。
- 新增配置 `WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_INTERVAL_SECONDS`、`WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_BATCH_SIZE` 和 `WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_RECLAIM_RETRY_DELAY_SECONDS`，并接入 `.env.example` / compose。
- `/health` 的 background maintenance snapshot 现在暴露 `background_maintenance.generated_payload_quality_notification_reclaim`；多实例可用 advisory lock key `background-maintenance:generated-payload-quality-notification-reclaim` 降低重复 reclaim tick。
- 该后台 tick 只做 metadata-only stuck-claim recovery；不发送 webhook、不读取 payload body、不保存/返回 raw webhook URL、不探测外部通知 worker。
- 测试：background maintenance tick success/noop/error/advisory lock、enabled loop invocation、env parsing 和 deployment asset baseline。

### 12.74td.11 Payload quality notification dry-run worker daemon

- 新增 `GeneratedSiteCrawlerService.payload_quality_alert_notification_worker_tick()`，把 claim-next、dry-run delivery placeholder 和 delivery-result 回写串成单个 bounded tick。
- 新增 CLI `webarchiver generated-site-crawler-payload-quality-alert-notification-worker-daemon` 和 compose profile `generated-payload-quality-notification-worker`；默认每 tick 领取最多一个 due notification，并以 `retry_scheduled` / `dry_run_notification_delivery_not_sent` 回写，不发送 webhook。
- worker daemon 返回值经 public payload sanitizer 去除 raw claim token；service tick 内部只用一次 raw claim token 完成 matching worker/token/lease 回写，响应不返回 raw token、不保存 raw webhook URL、不读取 payload body。
- 新增 `.env.example` 默认项 `WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_*`，覆盖 worker id、target key、tick interval、visibility timeout、retry delay 和 per-tick 上限。
- limitations 明确 `dry_run_delivery_placeholder_only`、`not_webhook_sender`、`not_secret_manager`、`not_alertmanager_delivery`、`not_distributed_notification_worker_fleet` 和 `not_exactly_once_worker_runtime`。
- 测试：service worker tick claim/idle、CLI parser/main delegation、daemon loop raw-token redaction 和 deployment asset baseline。

### 12.74td.12 Payload quality notification controlled send worker

- `webarchiver generated-site-crawler-payload-quality-alert-notification-worker-daemon` 新增显式 `--send`、`--webhook-url`、`--timeout-seconds` 和 `--allow-insecure-http`；默认仍 dry-run，不传 `--send` 时不要求 webhook URL。
- 新增 CLI 层 helper `deliver_next_generated_site_crawler_payload_quality_alert_notification()`，在单个 transaction 内 claim due notification、校验可选 `target_endpoint_hash_prefix`、HTTP POST 低基数 payload、再用 matching worker/claim token 回写 sent / retry_scheduled / failed。
- raw webhook URL 只来自 CLI/进程配置，不进入 public API、不写 DB、不出现在 daemon result；响应只返回 webhook URL hash prefix。raw claim token 只在内部用于 delivery-result guard，不从 delivery tick / daemon 返回。
- compose profile 新增 `WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_WEBHOOK_URL`、`WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_SEND`、`WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_ALLOW_INSECURE_HTTP` 和 `WEBARCHIVER_GENERATED_PAYLOAD_QUALITY_NOTIFICATION_WORKER_TIMEOUT_SECONDS`。只有 `SEND=true` 时 shell wrapper 才附加 `--send`。
- limitations 仍明确 `not_secret_manager`、`not_alertmanager_delivery`、`not_on_call_rotation_system`、`not_distributed_notification_worker_fleet` 和 `not_exactly_once_worker_runtime`；这是受控单进程 webhook sender，不是完整通知平台。
- 测试：controlled send success、target endpoint hash mismatch retry、daemon explicit send loop、parser/main delegation、compose/env baseline。

### 12.74td.13 Payload quality notification queue lag summary

- 扩展 `GeneratedSiteCrawlerService.payload_quality_alert_notification_queue_profile()` / `GET /api/generated-scripts/site-crawlers/payload-quality-alert-notification-queue-profile`，从简单 status sample 升级为 metadata-only delivery backlog / lag / claimed lease summary。
- 新增 `delivery_summary`：`pending_due_count`、`pending_delayed_count`、`retry_pending_count`、`claimed_active_count`、`claimed_expired_count`、`sent_count`、`failed_count`、`oldest_due_age_seconds` 和 `oldest_expired_claim_age_seconds`。
- 新增低基数 `error_kind_counts`、`http_status_counts`，每个 notification profile 增加 `seconds_until_next_attempt`、`due_lag_seconds`、`seconds_until_lease_expires`、`expired_claim_age_seconds`、`last_http_status` 和 explicit `webhook_url_returned=false` / `claim_token_returned=false` / `payload_body_returned=false`。
- profile 仍只做 bounded metadata sample，不读取 payload body、不发送 webhook、不返回 raw webhook URL、raw claim token、payload storage key、raw URL 或字段值。
- limitations 新增 `metadata_only_notification_lag_summary`；这是队列运行观测面，不是 Prometheus rule engine、Alertmanager、secret manager、reclaim executor 或 worker process probe。
- 测试：`test_payload_quality_alert_notification_queue_profile_summarizes_without_webhook_url` 覆盖 due/delayed/retry/claimed-expired/sent、HTTP/error counts 和 raw value redaction。

### 12.74td.14 Payload quality notification queue alert profile

- 新增 `GeneratedSiteCrawlerService.payload_quality_alert_notification_queue_alert_profile()` / `GET /api/generated-scripts/site-crawlers/payload-quality-alert-notification-queue-alert-profile`。
- 该 profile 复用 queue lag summary，按可配置 warning/critical threshold 评估 `pending_due_notifications`、`oldest_due_age_seconds`、`retry_pending_notifications`、`claimed_expired_notifications` 和 `failed_notifications`。
- 输出 `alert_status`、`alert_counts`、低基数 `alerts`、`thresholds`、status/error/HTTP counts 和原始 `delivery_summary`，便于 operator 或外部监控系统拉取后转成规则。
- 该入口只读 bounded metadata sample，不发送 webhook、不修改 queue、不读取 payload body、不返回 raw webhook URL、raw claim token 或 payload storage key。
- limitations 明确 `derived_from_payload_quality_alert_notification_queue_profile`、`metadata_only_notification_lag_summary`、`not_prometheus_rule_engine`、`not_notification_delivery` 和 `not_worker_liveness_probe`。
- 测试：`test_payload_quality_alert_notification_queue_alert_profile_summarizes_thresholds_without_raw_fields`、invalid threshold order、route delegation、400 mapping 和 route mount baseline。

### 12.74td.15 Frontier worker lease liveness alert profile

- 新增 `FrontierRunner.frontier_worker_lease_liveness_alert_profile()` / `GET /api/frontier/worker-leases/liveness-alert-profile`。
- 该 profile 复用 `kubernetes-inspired-frontier-worker-lease-liveness-profile-v1`，按可配置 warning/critical threshold 评估 `expiring_soon_frontier_worker_leases`、`expired_active_frontier_worker_leases` 和 `oldest_expired_active_lease_age_seconds`。
- 输出 `alert_status`、`alert_counts`、低基数 `alerts`、`thresholds`、`liveness_summary`、status/liveness counts 和 ownership summary，供外部监控轮询或 operator 排障。
- 该入口只读 bounded worker lease metadata，不 renew/release/acquire lease，不探测 worker 进程，不执行 rebalance，不返回 raw worker id。
- limitations 明确 `derived_from_frontier_worker_lease_liveness_profile`、`metadata_only_worker_lease_liveness_profile`、`not_prometheus_rule_engine`、`not_worker_process_probe`、`not_worker_membership_registry`、`not_auto_rebalance` 和 `not_exactly_once_worker_runtime`。
- 测试：`test_frontier_worker_lease_liveness_alert_profile_summarizes_thresholds_without_raw_worker_identity`、invalid threshold order、route delegation、400 mapping 和 route mount baseline。

### 12.74td.16 Frontier worker lease liveness runbook profile

- 新增 `FrontierRunner.frontier_worker_lease_liveness_runbook_profile()` / `GET /api/frontier/worker-leases/liveness-runbook-profile`。
- 该 profile 复用 frontier worker lease liveness alert profile，把 warning/critical alert 映射为 `recommended_actions`、`operator_steps`、`related_cli`、`related_api` 和 `automation_policy.auto_remediation=false`。
- 对 expiring-soon lease 建议检查 daemon 数量、运行 liveness profile、确认 tick/renew 在过期前发生；对 expired-active lease 建议检查 worker crash / supervisor restart，并在 review 后替换相关 shard worker；对 oldest expired age 建议优先处理最久过期 shard。
- 响应只读 bounded worker lease metadata，不 renew/release/acquire lease，不启动/停止 worker，不执行 rebalance，不返回 raw worker id。
- limitations 明确 `metadata_only_runbook_profile`、`operator_guidance_only`、`not_auto_remediation`、`not_on_call_rotation_system`、`not_worker_process_probe`、`not_worker_membership_registry` 和 `not_exactly_once_worker_runtime`。
- 测试：`test_frontier_worker_lease_liveness_runbook_profile_maps_alerts_to_operator_actions_without_raw_worker_identity`、route delegation、400 mapping 和 route mount baseline。

### 12.74td.17 Frontier worker lease liveness Prometheus metrics snapshot

- 新增 `FrontierRunner.frontier_worker_lease_liveness_prometheus_metrics()` / `GET /api/frontier/worker-leases/liveness-prometheus-metrics`。
- 该 profile 复用 frontier worker lease liveness runbook，输出 Prometheus text 0.0.4 snapshot：runbook status、recommended action count by severity、expiring-soon lease count、expired-active lease count、oldest expired-active age 和 bounded sample limit。
- 指标只使用固定 metric 名和 severity 这种低基数 label；不导出 worker id/hash、shard id、claim token、URL 或 payload 信息。
- 响应只读 bounded worker lease metadata，不 push metrics、不执行 Prometheus rule、不投递通知、不修改 lease、不探测 worker 进程。
- limitations 明确 `minimal_prometheus_text_snapshot`、`low_cardinality_metrics_only`、`not_prometheus_rule_engine`、`not_opentelemetry_exporter`、`not_worker_process_probe` 和 `raw_worker_identity_not_returned`。
- 测试：`test_frontier_worker_lease_liveness_prometheus_metrics_renders_low_cardinality_snapshot`、route delegation、400 mapping 和 route mount baseline。

### 12.74td.18 Frontier worker lease liveness Prometheus alert rule template

- 新增 `FrontierRunner.frontier_worker_lease_liveness_prometheus_alert_rules()` / `GET /api/frontier/worker-leases/liveness-prometheus-alert-rules`。
- 该 profile 不读取数据库，只输出 Prometheus YAML rule template；规则引用 frontier worker lease liveness metrics snapshot 中的 runbook status 和 expired-active count。
- rule annotations 的 runbook 指向 `GET /api/frontier/worker-leases/liveness-runbook-profile`，把告警落回只读 operator guidance。
- 响应不执行 Prometheus rule、不调用 Alertmanager、不投递通知、不修改 lease、不探测 worker 进程。
- limitations 明确 `prometheus_alert_rule_template`、`not_prometheus_rule_engine`、`not_alertmanager_delivery`、`not_notification_delivery`、`not_worker_process_probe` 和 `raw_worker_identity_not_returned`。
- 测试：`test_frontier_worker_lease_liveness_prometheus_alert_rules_template_references_metrics_and_runbook`、route delegation 和 route mount baseline。

### 12.74td.19 Frontier worker lease liveness webhook payload preview

- 新增 `FrontierRunner.frontier_worker_lease_liveness_webhook_payload_profile()` / `GET /api/frontier/worker-leases/liveness-webhook-payload-profile`。
- 该 profile 复用 frontier worker lease liveness runbook，输出 `kubernetes-inspired-frontier-worker-lease-liveness-webhook-payload-v1` 低基数 notification payload preview 和 `delivery_recommended`。
- payload 只含 alert status、min status、recommended action summary、alert summary、sample coverage、相关 profile 指针和 explicit delivery boundaries；不含 webhook URL、raw worker id、worker hash、claim token、URL 或 payload bytes。
- route 不接收 webhook URL、不发送 HTTP 请求、不写 notification queue；外部通知系统可拉取该 payload 后自行投递。
- limitations 明确 `low_cardinality_notification_payload`、`payload_preview_only`、`not_webhook_sender`、`not_notification_delivery`、`not_notification_retry_queue`、`not_secret_manager` 和 `not_alertmanager_delivery`。
- 测试：`test_frontier_worker_lease_liveness_webhook_payload_profile_builds_low_cardinality_payload_without_delivery`、invalid min status、route delegation、400 mapping 和 route mount baseline。

### 12.74td.20 Frontier worker lease liveness notification enqueue preview

- 新增 `FrontierRunner.frontier_worker_lease_liveness_notification_enqueue_preview()` / `GET /api/frontier/worker-leases/liveness-notification-enqueue-preview`。
- 该 profile 复用 frontier worker lease liveness webhook payload preview，按低基数 `target_key`、`min_status`、alert status、recommended action count 和 hour bucket 生成 deterministic notification key hash preview。
- 响应只返回 `notification_key_hash_prefix` 和 `notification_key_basis`，不返回 raw notification key；`enqueue_result_preview` 为 `would_enqueue` 或 `skipped_below_threshold`。
- 该入口不建表、不写 durable notification queue、不接收 webhook URL、不发送 HTTP、不修改 worker lease。
- limitations 明确 `enqueue_preview_only`、`durable_notification_queue_not_written`、`notification_key_hash_only_returned`、`not_webhook_sender`、`not_notification_delivery` 和 `not_notification_retry_queue`。
- 测试：`test_frontier_worker_lease_liveness_notification_enqueue_preview_builds_hash_only_contract`、raw-like target key rejection、route delegation、400 mapping 和 route mount baseline。

### 12.74td.21 Frontier ready queue lag alert profile

- 新增 `FrontierRunner.frontier_ready_queue_lag_alert_profile()` / `GET /api/frontier/ready-queue/lag-alert-profile`。
- 该 profile 复用 `nats-jetstream-inspired-frontier-ready-queue-lag-profile-v1`，按可配置 warning/critical threshold 评估 `sampled_ready_queue_rows`、`oldest_ready_queue_lag_seconds` 和 `ready_queue_lag_sample_truncated`。
- 输出 `alert_status`、`alert_counts`、低基数 `alerts`、`thresholds`、`lag_summary` 和 `sample_coverage`，供 operator 或外部监控先把 hot queue backlog lag 接入告警。
- 该入口只读 bounded ready queue sample，不加 row lock、不 claim、不写 queue、不依赖 worker lease、不返回 raw URL。
- limitations 明确 `derived_from_frontier_ready_queue_lag_profile`、`bounded_ready_rows_only`、`not_exact_queue_depth`、`not_throughput_metric`、`not_worker_lease`、`not_prometheus_rule_engine`、`not_notification_delivery` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_alert_profile_summarizes_thresholds_without_raw_urls`、invalid threshold order、route delegation、400 mapping 和 route mount baseline。

### 12.74td.22 Frontier ready queue lag runbook profile

- 新增 `FrontierRunner.frontier_ready_queue_lag_runbook_profile()` / `GET /api/frontier/ready-queue/lag-runbook-profile`。
- 该 profile 复用 ready queue lag alert profile，把 sampled ready row、oldest lag 和 sample truncation 的 warning/critical alert 映射为 `recommended_actions`、`operator_steps`、相关 CLI/API 和 `automation_policy.auto_remediation=false`。
- 对 sampled ready row 压力建议同时检查 lag profile、claim pressure profile 和 worker daemon 数量；对 oldest lag 建议按 shard / ready bucket 定位 backlog，并检查 host budget 或 worker lease pressure；对 sample truncation 建议提高 limit 或按 shard 缩窄观察，避免把 bounded sample 当成精确 queue depth。
- 响应只读 bounded ready queue metadata，不加 row lock、不 claim、不写 queue、不执行 auto-remediation、不返回 raw URL。
- limitations 明确 `metadata_only_runbook_profile`、`derived_from_frontier_ready_queue_lag_alert_profile`、`operator_guidance_only`、`not_auto_remediation`、`not_worker_process_probe`、`not_worker_lease` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_runbook_profile_maps_alerts_to_operator_actions_without_raw_urls`、route delegation、400 mapping 和 route mount baseline。

### 12.74td.23 Frontier ready queue lag Prometheus metrics snapshot

- 新增 `FrontierRunner.frontier_ready_queue_lag_prometheus_metrics()` / `GET /api/frontier/ready-queue/lag-prometheus-metrics`。
- 该 profile 复用 ready queue lag runbook profile，输出 Prometheus text 0.0.4 snapshot：runbook status、recommended action count by severity、bounded sampled ready row count、oldest ready lag、sample truncated flag 和 sample limit。
- 指标只使用固定 metric 名和 severity 这种低基数 label；不导出 URL、host、worker id/hash、shard id、ready bucket 或 claim token。
- 响应只读 bounded ready queue metadata，不 push metrics、不执行 Prometheus rule、不投递通知、不加 row lock、不 claim、不写 queue。
- limitations 明确 `minimal_prometheus_text_snapshot`、`low_cardinality_metrics_only`、`derived_from_frontier_ready_queue_lag_runbook_profile`、`not_prometheus_rule_engine`、`not_opentelemetry_exporter`、`not_notification_delivery`、`not_queue_mutation` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_prometheus_metrics_renders_low_cardinality_snapshot`、route delegation、400 mapping 和 route mount baseline。

### 12.74td.24 Frontier ready queue lag Prometheus alert rule template

- 新增 `FrontierRunner.frontier_ready_queue_lag_prometheus_alert_rules()` / `GET /api/frontier/ready-queue/lag-prometheus-alert-rules`。
- 该 profile 不读取数据库，只输出 Prometheus YAML rule template；规则引用 ready queue lag metrics snapshot 中的 runbook status 和 sample truncated flag。
- rule annotations 的 runbook 指向 `GET /api/frontier/ready-queue/lag-runbook-profile`，把告警落回只读 operator guidance。
- 响应不执行 Prometheus rule、不调用 Alertmanager、不投递通知、不加 row lock、不 claim、不写 queue。
- limitations 明确 `prometheus_alert_rule_template`、`derived_from_frontier_ready_queue_lag_prometheus_metrics`、`not_prometheus_rule_engine`、`not_alertmanager_delivery`、`not_notification_delivery`、`not_queue_mutation` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_prometheus_alert_rules_template_references_metrics_and_runbook`、route delegation 和 route mount baseline。

### 12.74td.25 Frontier ready queue lag webhook payload preview

- 新增 `FrontierRunner.frontier_ready_queue_lag_webhook_payload_profile()` / `GET /api/frontier/ready-queue/lag-webhook-payload-profile`。
- 该 profile 复用 ready queue lag runbook profile，输出 `nats-jetstream-inspired-frontier-ready-queue-lag-webhook-payload-v1` 低基数 notification payload preview 和 `delivery_recommended`。
- payload 只含 alert status、min status、recommended action summary、alert summary、sample coverage、相关 profile 指针和 explicit delivery boundaries；不含 webhook URL、raw URL、host、worker identity、shard / ready bucket 维度、claim token 或 payload bytes。
- route 不接收 webhook URL、不发送 HTTP 请求、不写 notification queue；外部通知系统可拉取该 payload 后自行投递。
- limitations 明确 `low_cardinality_notification_payload`、`payload_preview_only`、`not_webhook_sender`、`not_notification_delivery`、`not_notification_retry_queue`、`not_secret_manager`、`not_queue_mutation` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_webhook_payload_profile_builds_low_cardinality_payload_without_delivery`、invalid min status、route delegation、400 mapping 和 route mount baseline。

### 12.74td.26 Frontier ready queue lag notification enqueue preview

- 新增 `FrontierRunner.frontier_ready_queue_lag_notification_enqueue_preview()` / `GET /api/frontier/ready-queue/lag-notification-enqueue-preview`。
- 该 profile 复用 ready queue lag webhook payload preview，按低基数 `target_key`、`min_status`、alert status、recommended action count 和 hour bucket 生成 deterministic notification key hash preview。
- 响应只返回 `notification_key_hash_prefix` 和 `notification_key_basis`，不返回 raw notification key；`enqueue_result_preview` 为 `would_enqueue` 或 `skipped_below_threshold`。
- 该入口不建表、不写 durable notification queue、不接收 webhook URL、不发送 HTTP、不加 row lock、不 claim、不写 ready queue。
- limitations 明确 `enqueue_preview_only`、`durable_notification_queue_not_written`、`notification_key_hash_only_returned`、`not_webhook_sender`、`not_notification_delivery`、`not_notification_retry_queue`、`not_queue_mutation` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_notification_enqueue_preview_builds_hash_only_contract`、raw-like target key rejection、route delegation、400 mapping 和 route mount baseline。

### 12.74td.27 Frontier ready queue lag durable notification enqueue

- 新增迁移 0089 和 ORM 表 `frontier_ready_queue_lag_notifications`，作为 ready queue lag alert 的最小 durable notification queue handoff。
- 新增 `FrontierRunner.frontier_ready_queue_lag_notification_enqueue()` / `POST /api/frontier/ready-queue/lag-notifications-enqueue`。
- enqueue 复用低基数 webhook payload profile，只在 alert status 达到 `min_status` 时写 pending notification row；重复 target/status/action/hour bucket 会按 deterministic notification key 去重。
- row 只保存 target key、notification kind/status、min/alert status、attempt/retry timestamps、HTTP/error slots、低基数 `payload_json` 和 `delivery_json`；不保存 raw webhook URL、raw notification key、raw URL、host、worker identity、shard / bucket 维度、claim token 或 payload bytes。
- public response 只返回 notification key hash prefix、enqueue result 和 compact payload metadata；不返回 raw notification key，也不执行投递。
- limitations 明确 `durable_notification_queue_enqueue_only`、`notification_key_hash_only_returned`、`not_raw_webhook_url_store`、`not_webhook_sender`、`not_notification_delivery`、`not_notification_retry_queue`、`not_queue_mutation` 和 `raw_urls_not_returned`。
- 测试：`test_frontier_ready_queue_lag_notification_enqueue_writes_low_cardinality_queue_row`、duplicate skip、invalid max attempts、route delegation、400 mapping 和 route mount baseline。

### 12.74td.28 Frontier ready queue lag notification queue profile

- 新增 `FrontierRunner.frontier_ready_queue_lag_notification_queue_profile()` / `GET /api/frontier/ready-queue/lag-notification-queue-profile`。
- 该 profile 只读 bounded `frontier_ready_queue_lag_notifications` metadata，按 `next_attempt_at,id` sample，可选 `target_key` 过滤。
- 输出 status / alert status / notification kind / error kind / HTTP status counts、pending due / delayed、retry pending、sent / failed 和 oldest due age。
- 每个 notification profile 只返回 notification id、notification key hash prefix、target key、低基数状态、attempt counters、next attempt lag、payload/delivery profile 名称和 HTTP/error metadata；不返回 raw notification key、webhook URL、claim token、payload body、raw URL、host、worker identity 或 shard / bucket 维度。
- limitations 明确 `bounded_frontier_ready_queue_lag_notification_queue_profile`、`metadata_only_notification_queue_sample`、`metadata_only_notification_lag_summary`、`notification_key_hash_only_returned`、`raw_webhook_urls_not_returned`、`not_notification_delivery`、`not_notification_claim_next` 和 `not_notification_retry_worker`。
- 测试：`test_frontier_ready_queue_lag_notification_queue_profile_summarizes_metadata_without_raw_keys`、route delegation、400 mapping 和 route mount baseline。

### 12.74td.29 Frontier ready queue lag notification claim-next handoff

- 新增迁移 0090，为 `frontier_ready_queue_lag_notifications` 增加 `claimed_by`、`claimed_by_hash_prefix`、`claim_token_hash`、`claim_token_hash_prefix`、`claimed_at`、`lease_expires_at` 和 claim index。
- 新增 `FrontierRunner.claim_next_frontier_ready_queue_lag_notification()` / `POST /api/frontier/ready-queue/lag-notification-claim-next`。
- claim-next 只领取一个 `status=pending` 且 `next_attempt_at <= now` 的 due notification，使用 `SKIP LOCKED`，可按 `target_key` 过滤，并把 row 标记为 `claimed`。
- raw claim token 只在成功 claim 响应中返回一次；DB 只保存 sha256 hash 和 hash prefix，delivery metadata 只记录 worker id hash prefix、claim token hash prefix、claimed/lease timestamps 和 claim attempt count。
- 响应不返回 raw notification key、raw webhook URL、payload body、raw URL、host、worker identity 原文、shard / bucket 维度或 payload bytes；该入口也不投递通知、不执行 retry/reclaim、不自动修复。
- limitations 明确 `frontier_ready_queue_lag_notification_claim_next`、`claim_token_returned_once`、`claim_token_hash_only_persisted`、`external_notification_delivery_worker_handoff_only`、`not_webhook_sender`、`not_alertmanager_delivery` 和 `raw_webhook_urls_not_returned`。
- 测试：claim success token-once、idle when none due、invalid timeout、route delegation、400 mapping 和 route mount baseline。

### 12.74td.30 Frontier ready queue lag notification delivery result record

- 新增 `FrontierRunner.record_frontier_ready_queue_lag_notification_delivery_result()` / `POST /api/frontier/ready-queue/lag-notifications/{notification_id}/delivery-result`。
- 该 endpoint 只记录外部通知 worker 的 sent / retry_scheduled / failed 结果，不发送 HTTP、不接收 webhook URL、不读取 payload bytes。
- 对已 claimed row，要求 matching `worker_id` 和一次性 claim token；DB 内只比较 token hash，并在成功记录后清除 claim metadata。
- `sent` 会标记 sent、记录 `delivered_at`、HTTP status 和 last delivery metadata；`retry_scheduled` 会把 row 放回 pending 并设置 `next_attempt_at=now+retry_delay_seconds`；`failed` 会标记 failed。
- response 只返回 notification key hash prefix、低基数状态、attempt count、HTTP/error metadata 和 execution policy；不返回 raw notification key、raw webhook URL、raw claim token、raw URL、host、worker identity 原文、shard / bucket 维度或 payload body。
- limitations 明确 `frontier_ready_queue_lag_notification_delivery_record`、`external_delivery_result_record_only`、`claim_token_hash_only_verified`、`not_webhook_sender`、`not_alertmanager_delivery`、`raw_webhook_urls_not_returned` 和 `raw_urls_not_returned`。
- 测试：sent record、claimed token mismatch + success、retry scheduling、invalid result、route delegation、400 mapping 和 route mount baseline。

### 12.74td.31 Frontier ready queue lag notification expired-claim reclaim

- 新增 `FrontierRunner.reclaim_expired_frontier_ready_queue_lag_notification_claims()` / `POST /api/frontier/ready-queue/lag-notification-reclaim-expired`。
- reclaim bounded 扫描 `status=claimed` 且 `lease_expires_at <= now` 的 notification rows，使用 `SKIP LOCKED`，按 `lease_expires_at,id` 顺序处理。
- 若 claim attempt count 未达到 `max_attempts`，row 会清除 claim metadata 并回到 pending，`next_attempt_at=now+retry_delay_seconds`；达到上限则标记 failed、记录 `last_error_kind=claim_lease_expired`。
- `delivery_json.last_expired_claim_reclaim` 只保存 previous worker/token hash prefix、claim/lease timestamps、claim attempt count、max attempts 和 reclaim result；不返回 raw claim token、不记录 raw webhook URL、不发送通知。
- response 只返回 notification key hash prefix、低基数状态和 reclaim result；不返回 raw notification key、webhook URL、claim token、payload body、raw URL、host、worker identity 原文或 shard/bucket 维度。
- limitations 明确 `frontier_ready_queue_lag_notification_expired_claim_reclaim`、`bounded_expired_claim_reclaim`、`claim_token_hash_only_cleared`、`not_webhook_sender`、`not_alertmanager_delivery` 和 `raw_webhook_urls_not_returned`。
- 测试：requeue without token、failed after max claims、invalid retry delay、route delegation、400 mapping 和 route mount baseline。

### 12.74td.32 Frontier ready queue lag notification worker tick

- 新增 `FrontierRunner.frontier_ready_queue_lag_notification_worker_tick()` / `POST /api/frontier/ready-queue/lag-notification-worker-tick`。
- 该 tick 把 claim-next 和 delivery-result record 串成一个单次同步 worker primitive：每 tick 最多 claim 一个 due notification。
- 当前只支持 `dry_run=True`。claim 成功后不会发送 webhook，而是用内部一次性 claim token 调用 delivery-result，写入 `retry_scheduled` 和 `error_kind=dry_run_notification_delivery_not_sent`。
- public tick response 会移除 raw claim token，并把 `claim_token_returned_once=false`；DB 仍只保存/验证 token hash，dry-run delivery result 后清除 claim metadata。
- idle 时返回 `worker_tick_result=no_pending_notification`、`delivery_result=idle` 和原 claim response；不记录 delivery result。
- limitations 明确 `frontier_ready_queue_lag_notification_worker_tick`、`single_notification_per_tick`、`dry_run_delivery_placeholder_only`、`not_webhook_sender`、`not_alertmanager_delivery` 和 `raw_webhook_urls_not_returned`。
- 测试：dry-run claim + retry record 不泄露 raw token、idle when none due、send mode rejection、route delegation、400 mapping 和 route mount baseline。

### 12.74td.33 Frontier ready queue lag notification worker daemon

- 新增 CLI `frontier-ready-queue-lag-notification-worker-daemon` 和 `run_frontier_ready_queue_lag_notification_worker_daemon()`。
- daemon 以 bounded loop 调用 `FrontierRunner.frontier_ready_queue_lag_notification_worker_tick(dry_run=True)`，支持 `--worker-id`、`--target-key`、`--tick-interval-seconds`、`--visibility-timeout-seconds`、`--retry-delay-seconds`、`--max-notifications-per-tick` 和 `--max-ticks`；后续 12.74td.34 已补显式 `--send` webhook sender。
- 返回 `nats-jetstream-inspired-frontier-ready-queue-lag-notification-worker-daemon-run-v1` summary，统计 tick count、worker tick call count、retry scheduled、idle tick 和 low-cardinality tick result counts。
- public summary 只返回 `worker_id_hash_prefix` 和 sanitized `last_tick`；不返回 raw worker id、raw claim token、raw webhook URL、raw notification key、raw URL、host、shard / bucket 维度或 payload bytes。
- 当前 daemon 默认是 dry-run placeholder；显式 sender 见 12.74td.34，secret manager、Alertmanager delivery、distributed notification worker fleet 和 exactly-once worker runtime 仍是后续缺口。
- 测试：parser coverage、daemon dry-run tick no raw token、CLI main summary dispatch。

### 12.74td.34 Frontier ready queue lag notification explicit webhook sender

- 新增 `deliver_next_frontier_ready_queue_lag_notification()`，并扩展 `frontier-ready-queue-lag-notification-worker-daemon` 支持 `--send --webhook-url`、`--allow-insecure-http` 和 `--timeout-seconds`。
- 默认仍 dry-run；只有显式 `--send` 时才 claim 一个 due notification、POST `payload_json` 中的低基数 webhook payload，并用 matching worker / claim token 回写 sent / retry_scheduled / failed。
- raw webhook URL 只来自进程参数，不写入 DB、不进入 notification row、不返回 public summary；daemon / delivery tick 只返回 `webhook_url_hash_prefix`、scheme、HTTP status 和低基数 error kind。
- raw claim token 仍只来自 claim-next 的一次性内部 handoff，delivery tick 和 daemon summary 都通过 sanitizer 移除；DB 只保存/验证 token hash。
- 当前 sender 是 single-process explicit webhook worker，不是 secret manager、Alertmanager delivery、on-call rotation、distributed notification worker fleet 或 exactly-once runtime。
- 测试：parser send flags、delivery POST + result record 不泄露 raw URL/token、daemon explicit send path、CLI main summary dispatch。

### 12.74td.35 Frontier ready queue lag notification webhook endpoint secret-style input

- 扩展 `frontier-ready-queue-lag-notification-worker-daemon` 支持 `--webhook-url-env` 和 `--webhook-url-file`，与 `--webhook-url` 互斥。
- 显式 `--send` 时必须且只能提供 literal/env/file 其中一个 endpoint source；env source 从进程环境读取，file source 从 mounted secret-style 文件读取首行/内容并 trim。
- public daemon summary 只返回 `webhook_url_hash_prefix`、`webhook_url_source` 和 `webhook_url_returned=false`；不返回 raw env value、raw mounted file path 或 raw URL。
- delivery worker 仍只在进程内短暂使用 raw endpoint，DB row 只保存 delivery result、HTTP/error metadata 和 token hash evidence，不保存 raw webhook URL。
- 该能力是运行时 secret-style input boundary，不是外部 secret manager、token rotation、Alertmanager delivery、distributed notification worker fleet 或 exactly-once runtime。
- 测试：parser env/file flags、daemon env source delivery、daemon file source delivery、missing env rejection、source mutual exclusion。

### 12.74td.36 Frontier ready queue lag notification webhook readiness profile

- 新增 CLI `frontier-ready-queue-lag-notification-webhook-readiness-profile` 和 `frontier_ready_queue_lag_notification_webhook_readiness_profile()`。
- profile 输出 `nats-jetstream-inspired-frontier-ready-queue-lag-notification-webhook-readiness-profile-v1`，在显式发送前检查 literal/env/file endpoint 来源、HTTPS/HTTP 策略和 timeout 范围。
- readiness 只返回 `readiness_status`、blockers/warnings、`webhook_url_hash_prefix`、`webhook_url_source`、scheme 和 execution policy；不返回 raw webhook URL、raw env name 或 raw file path。
- execution policy 明确 `local_configuration_only=true`、`notification_delivery_performed=false`、`database_session_opened=false`、`notification_claim_performed=false` 和 `claim_token_returned=false`。
- 该能力是发送前本地 guard，不是 secret manager、token rotation、Alertmanager delivery、distributed notification worker fleet 或 sender 自身。
- 测试：parser readiness command、env source ready 且不泄露、missing env/unreadable file/insecure HTTP blocked、CLI main summary dispatch。

### 12.74td.37 Frontier worker lease liveness durable notification enqueue

- 新增迁移 0091 和 ORM 表 `frontier_worker_lease_liveness_notifications`，作为 worker lease liveness alert 的最小 durable notification queue handoff。
- 新增 `FrontierRunner.frontier_worker_lease_liveness_notification_enqueue()` 和 `POST /api/frontier/worker-leases/liveness-notifications-enqueue`。
- enqueue 复用 liveness webhook payload profile；只有 alert 达到 `min_status` 时才写 pending row，低于阈值返回 `skipped_below_threshold`。
- notification key 按 target、min status、alert status、recommended action count 和 hour bucket 派生并去重；public response 只返回 `notification_key_hash_prefix`，不返回 raw notification key。
- row 只保存 target key、notification kind/status、低基数 alert status、attempt counters、next attempt time、payload JSON 和 delivery metadata；不保存 raw webhook URL、raw worker id、worker hash 维度或 raw notification key。
- 当前只提供 durable enqueue，不提供 claim-next、delivery result、expired reclaim、webhook sender、secret manager、Alertmanager delivery 或 distributed notification worker fleet；后续 12.74td.38 已补 metadata-only queue profile。
- 测试：ORM table exposure、runner enqueue/enqueue skip/existing/max-attempt validation、route delegation、route mount。

### 12.74td.38 Frontier worker lease liveness notification queue profile

- 新增 `FrontierRunner.frontier_worker_lease_liveness_notification_queue_profile()` 和 `GET /api/frontier/worker-leases/liveness-notification-queue-profile`。
- profile 输出 `kubernetes-inspired-frontier-worker-lease-liveness-notification-queue-profile-v1`，只读 bounded `frontier_worker_lease_liveness_notifications` metadata。
- 汇总 status / alert / kind / error / HTTP counts、pending due / delayed、retry pending、sent / failed 和 oldest due age，并返回 bounded notification profiles。
- 每个 notification profile 只返回 notification id、notification key hash prefix、target key、低基数状态、attempt counters、due timing、HTTP/error kind 和 payload/delivery profile 名称。
- 不返回 payload body、raw notification key、raw webhook URL、raw worker identity 或 claim token；不 claim、不发送、不修改 worker lease 或 queue row。
- 当前 liveness notification 链路后续 12.74td.39 已补 claim-next，12.74td.40 已补 delivery result，12.74td.41 已补 expired reclaim，12.74td.42 已补 dry-run worker tick，12.74td.43 已补 bounded dry-run daemon，12.74td.44 已补显式 webhook sender；仍没有 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery 或 distributed notification worker fleet。
- 测试：runner queue profile metadata summary / leak guard、route delegation、route mount。

### 12.74td.39 Frontier worker lease liveness notification claim-next handoff

- 新增迁移 0092，为 `frontier_worker_lease_liveness_notifications` 增加 `claimed_by`、`claimed_by_hash_prefix`、`claim_token_hash`、`claim_token_hash_prefix`、`claimed_at`、`lease_expires_at` 和 claim index。
- 新增 `FrontierRunner.claim_next_frontier_worker_lease_liveness_notification()` 和 `POST /api/frontier/worker-leases/liveness-notification-claim-next`。
- claim-next bounded 扫描 `status=pending` 且 `next_attempt_at <= now` 的 due notification，使用 `SKIP LOCKED`，可选 `target_key` 过滤，成功后把 row 标记为 `claimed`。
- raw claim token 只在成功响应中返回一次；DB 只保存 token hash / prefix，`delivery_json.active_claim` 也只记录 worker/token hash prefix 和 lease 时间。
- public response 只返回 notification key hash prefix、worker id hash prefix、低基数 notification metadata 和脱敏 payload；不会返回 raw notification key、raw worker identity、raw webhook URL 或 token-like payload 字段。
- 当前能力只是 external notification worker handoff，不发送 webhook；后续 12.74td.40 已补 delivery result record，12.74td.41 已补 expired reclaim，12.74td.42 已补 dry-run worker tick，12.74td.43 已补 bounded dry-run daemon，12.74td.44 已补显式 webhook sender，仍缺 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery 和 distributed notification worker fleet。
- 测试：claim-next token once / no raw identity、idle without token、invalid timeout、route delegation、400 mapping、route mount、ORM/migration metadata。

### 12.74td.40 Frontier worker lease liveness notification delivery result ledger

- 新增 `FrontierRunner.record_frontier_worker_lease_liveness_notification_delivery_result()` 和 `POST /api/frontier/worker-leases/liveness-notifications/{notification_id}/delivery-result`。
- 支持外部 worker 回写 `sent` / `retry_scheduled` / `failed`；`retry_scheduled` 会把 row 放回 pending 并设置 `next_attempt_at=now+retry_delay_seconds`。
- 对已 claimed row，delivery-result 必须提交 matching `worker_id` 和一次性 `claim_token`，服务端只比较 worker hash prefix 与 claim token hash，并要求 claim lease 未过期。
- 成功记录后会清除 `claimed_by`、`claimed_by_hash_prefix`、`claim_token_hash`、`claim_token_hash_prefix`、`claimed_at` 和 `lease_expires_at`。
- `delivery_json.last_delivery_result` 只保存低基数 result/http/error/retry metadata，并声明 `notification_delivery_performed_by_endpoint=false`、`raw_webhook_url_recorded=false`、`raw_worker_identity_recorded=false`。
- response 只返回 notification key hash prefix、低基数状态、attempt count、HTTP/error metadata 和 execution policy；不返回 raw notification key、raw webhook URL、raw claim token、raw worker identity 或 payload body。
- 当前能力是 external delivery result record only，不发送 webhook、不读取 payload body；后续 12.74td.41 已补 expired reclaim，12.74td.42 已补 dry-run worker tick，12.74td.43 已补 bounded dry-run daemon，12.74td.44 已补显式 webhook sender，仍缺 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery 和 distributed notification worker fleet。
- 测试：sent record leak guard、claimed token mismatch + success、retry scheduling、invalid result、route delegation、400 mapping 和 route mount baseline。

### 12.74td.41 Frontier worker lease liveness notification expired-claim reclaim

- 新增 `FrontierRunner.reclaim_expired_frontier_worker_lease_liveness_notification_claims()` 和 `POST /api/frontier/worker-leases/liveness-notification-reclaim-expired`。
- reclaim bounded 扫描 `status=claimed` 且 `lease_expires_at <= now` 的 liveness notification rows，使用 `SKIP LOCKED`，按 `lease_expires_at,id` 顺序处理。
- 若 claim attempt count 未达到 `max_attempts`，row 会清除 claim metadata 并回到 pending，`next_attempt_at=now+retry_delay_seconds`；达到上限则标记 failed、记录 `last_error_kind=claim_lease_expired`。
- `delivery_json.last_expired_claim_reclaim` 只保存 previous worker/token hash prefix、claim/lease timestamps、claim attempt count、max attempts 和 reclaim result；不返回 raw claim token、不记录 raw webhook URL、不记录 raw worker identity、不发送通知。
- response 只返回 notification key hash prefix、低基数状态和 reclaim result；不返回 raw notification key、webhook URL、claim token、payload body 或 raw worker identity。
- 当前能力是 bounded stuck-claim recovery，不发送 webhook、不读取 payload body、不探测 worker 进程；后续 12.74td.42 已补 dry-run worker tick，12.74td.43 已补 bounded dry-run daemon，12.74td.44 已补显式 webhook sender，仍缺 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery 和 distributed notification worker fleet。
- 测试：requeue without token、failed after max claims、invalid retry delay、route delegation、400 mapping 和 route mount baseline。

### 12.74td.42 Frontier worker lease liveness notification worker tick

- 新增 `FrontierRunner.frontier_worker_lease_liveness_notification_worker_tick()` 和 `POST /api/frontier/worker-leases/liveness-notification-worker-tick`。
- 该 tick 把 claim-next 和 delivery-result record 串成一个单次同步 worker primitive：每 tick 最多 claim 一个 due liveness notification。
- 当前只支持 `dry_run=True`。claim 成功后不会发送 webhook，而是用内部一次性 claim token 调用 delivery-result，写入 `retry_scheduled` 和 `error_kind=dry_run_notification_delivery_not_sent`。
- public tick response 会移除 raw claim token，并把 `claim_token_returned_once=false`；DB 仍只保存/验证 token hash，dry-run delivery result 后清除 claim metadata。
- idle 时返回 `worker_tick_result=no_pending_notification`、`delivery_result=idle` 和原 claim response；不记录 delivery result。
- response 不返回 raw notification key、raw worker identity、raw webhook URL、raw claim token 或 payload body。
- 当前 worker tick 是 dry-run placeholder primitive，不发送 webhook、不读取 payload body、不探测 worker 进程；后续 12.74td.43 已补 bounded dry-run daemon，12.74td.44 已补显式 webhook sender，仍缺 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery 和 distributed notification worker fleet。
- 测试：dry-run claim + retry record 不泄露 raw token/worker/url、idle when none due、send mode rejection、route delegation、400 mapping 和 route mount baseline。

### 12.74td.43 Frontier worker lease liveness notification worker daemon

- 新增 CLI `frontier-worker-lease-liveness-notification-worker-daemon` 和 `run_frontier_worker_lease_liveness_notification_worker_daemon()`。
- daemon 以 bounded loop 调用 `FrontierRunner.frontier_worker_lease_liveness_notification_worker_tick(dry_run=True)`，支持 `--worker-id`、`--target-key`、`--tick-interval-seconds`、`--visibility-timeout-seconds`、`--retry-delay-seconds`、`--max-notifications-per-tick` 和 `--max-ticks`。
- 返回 `kubernetes-inspired-frontier-worker-lease-liveness-notification-worker-daemon-run-v1` summary，统计 tick count、worker tick call count、retry scheduled、idle tick 和 low-cardinality tick result counts。
- public summary 只返回 `worker_id_hash_prefix` 和 sanitized `last_tick`；不返回 raw worker id、raw claim token、raw webhook URL、raw notification key、raw worker identity 或 payload body。
- 当前 daemon 默认 dry-run；后续 12.74td.44 已补显式 `--send --webhook-url` sender，仍缺 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery、distributed notification worker fleet 和 exactly-once worker runtime。
- 测试：parser coverage、daemon dry-run tick no raw token/identity、CLI main summary dispatch。

### 12.74td.44 Frontier worker lease liveness notification explicit webhook sender

- 新增 `deliver_next_frontier_worker_lease_liveness_notification()`，并扩展 `frontier-worker-lease-liveness-notification-worker-daemon` 支持 `--send --webhook-url`、`--allow-insecure-http` 和 `--timeout-seconds`。
- 默认仍 dry-run；只有显式 `--send` 时才 claim 一个 due liveness notification、POST `payload_json` 中的低基数 webhook payload，并用 matching worker / claim token 回写 sent / retry_scheduled / failed。
- raw webhook URL 只来自进程参数，不写入 DB、不进入 notification row、不返回 public summary；daemon / delivery tick 只返回 `webhook_url_hash_prefix`、scheme、HTTP status 和低基数 error kind。
- raw claim token 仍只来自 claim-next 的一次性内部 handoff，delivery tick 和 daemon summary 都通过 sanitizer 移除；DB 只保存/验证 token hash。
- 当前 sender 是 single-process explicit webhook worker，不是 env/file secret-style endpoint input、webhook readiness profile、secret manager、Alertmanager delivery、on-call rotation、distributed notification worker fleet 或 exactly-once runtime。
- 测试：parser send flags、delivery POST + result record 不泄露 raw URL/token/identity、daemon explicit send path、CLI main summary dispatch。
