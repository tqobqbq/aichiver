# 外部项目调研总索引

调研日期：2026-05-14

本目录（`docs/external-project-research/`）按“每个外部项目一个文件夹”组织，目标不是做泛泛的竞品列表，而是围绕 WebArchiver 的三条主线，拆出可直接借鉴的实现边界、运行时模型和治理思路。

补充路线图文档：

- `webarchiver-evolution-roadmap.md`：把这些项目压缩成面向本仓库自己的分阶段演进路线图

## 本仓库三条主线的当前锚点

### 1. 类 Wayback Machine 的网页保存 / 回放

当前代码锚点：

- `src/webarchiver/capture/`
- `src/webarchiver/replay/`
- `src/webarchiver/application/capture_manifest.py`
- `src/webarchiver/render_context.py`
- `src/webarchiver/render_interpretation.py`
- `docs/architecture.md`

当前特征：

- 以 artifact 作为归档证据。
- 以 `render_view(capture_id)` 作为统一渲染面。
- 已有 export manifest、轻量 replay QA、WARC readiness 和 WACZ component descriptor，但还不是完整 WACZ / replay runtime。

### 2. 类搜索引擎的自动迭代爬取调度

当前代码锚点：

- `src/webarchiver/application/frontier.py`
- `src/webarchiver/scheduler/`
- `src/webarchiver/scoring/`
- `src/webarchiver/search/`
- `src/webarchiver/topic_review.py`
- `config/topic-profile.json`

当前特征：

- `urls` 表承载调度状态。
- 已有 topic frontier、topic review、link/topic scorer、DOM link context、lease/audit、domain cooldown。
- search/indexing 已有 readable text、structured fields、topic-aware ranking、snippet 和 lightweight query analyzer。
- 还缺更成熟的 URL 生命周期、host budget、自适应 recrawl、streaming stage 拆分。

### 3. AI 生成站点特化抓取脚本 / 只保存有用信息

当前代码锚点：

- `src/webarchiver/application/generated_workflow.py`
- `src/webarchiver/application/generated_benchmarks.py`
- `src/webarchiver/ai/`
- `src/webarchiver/extract/`
- `src/webarchiver/route_packages/`
- `src/webarchiver/worker/`

当前特征：

- 已有 summarize/profile/generate/register/evaluate 串联流程。
- 已有 typed `extraction_schema`、benchmark dataset、trial worker 边界、capability policy。
- 目前仍以“生成 Python 脚本”作为主输出，规则/DSL/IR 边界还不够强。

## 项目筛选原则

- 以高质量开源项目为主体。
- 只有在公开资料足够具体时，才纳入大厂或成熟商业产品。
- “值得调研”至少满足一条：
  - 架构边界清楚。
  - 调度、回放、提取、治理等运行机制公开得足够具体。
  - 能为 WebArchiver 的某条主线提供明确启发，而不是只给营销口号。

## 项目目录

### 主线 1：网页保存 / 回放 / 归档证据

- `archivebox/`
- `archiveweb-page/`
- `brozzler/`
- `browsertrix-crawler/`
- `common-crawl/`
- `clueweb22/` *(2026-05-23 新增，用于 10B 文档 tier B/A/L 分层 corpus / pseudo search log soft label 启发，对照本项目 tier readiness profile 边界规划)*
- `heritrix3/`
- `archivematica/` *(2026-05-22 新增，用于 PREMIS preservation event/agent metadata / append-only audit ledger capacity plan)*
- `lockss/` *(2026-05-22 新增，用于 multi-replica payload preservation quorum / audit-repair capacity plan)*
- `memento/`
- `ocfl/` *(2026-05-22 新增，用于 content-addressed artifact lifecycle / sharded inventory sidecar plan)*
- `outbackcdx/`
- `openwayback/`
- `pywb/`
- `replayweb-page/`
- `solrwayback/`
- `wacz/`
- `bagit/`
- `py-wacz/`
- `warcio/`
- `warcprox/`
- `warc-revisit-records/`
- `zstandard-dictionary/` *(2026-05-22 更新，用于 zstd dictionary training / artifact registry / mapping index capacity plan)*
- `amazon-s3-inventory/` *(2026-05-21 新增，用于十亿级 artifact object inventory audit / Batch Operations manifest policy)*
- `s3-object-lock/` *(2026-05-22 新增，用于 artifact object lock / retention readiness profile)*
- `apache-ozone/` *(2026-05-22 新增，用于 billions-of-objects artifact storage namespace / S3-compatible backend profile)*
- `seaweedfs/` *(2026-05-22 新增，用于 small-object artifact storage backend capability profile / O(1) access design reference)*
- `restic/` *(2026-05-23 新增，用于 content-defined chunking (Rabin) / SHA-256 chunk dedupe / ~16 MiB pack file 边界规划，与 warc-revisit-records / zstandard-dictionary / apache-ozone / seaweedfs 互补)*

### 主线 2：frontier / 调度 / 迭代抓取

- `scrapy/`
- `scrapy-redis/` *(2026-05-22 新增，用于 Redis sorted-set 分布式 frontier / 多 worker hot queue 边界规划)*
- `apache-nutch/` *(2026-05-22 更新，用于 FetchSchedule / AdaptiveFetchSchedule-inspired refetch due-window capacity plan 和 adaptive refetch status profile)*
- `apache-stormcrawler/` *(2026-05-22 更新，用于 status stream / next fetch date-inspired refetch due-window capacity plan 和 adaptive refetch status profile)*
- `crawler-commons/`
- `url-frontier/` *(2026-05-22 新增，用于 URLFrontier GetURLs / SetURLs service contract boundary planning)*
- `crawler4j/` *(2026-05-22 新增，用于 fixed politeness delay / resumable crawler boundary planning)*
- `google-robotstxt/`
- `lucene/`
- `tantivy/`
- `opensearch/`
- `apache-solr-deduplication/`
- `apache-solr-ltr/` *(2026-05-22 新增，用于 frontier LTR feature store / feature logging readiness)*
- `metarank/` *(2026-05-23 新增，用于 frontier ranking feedback readiness / bounded event join profile)*
- `norconex/`
- `ache/`
- `frontera/`
- `yacy/`
- `mwmbl/` *(2026-05-23 新增，用于 user-curated lightweight search engine / browser-extension push frontier / compact tiny-pages index design)*
- `marginalia-search/` *(2026-05-23 新增，用于 anti-SEO ranker signals / reverse-PageRank small-domain priority / single-operator deploy baseline)*
- `colly/`
- `river/`
- `evidently/`
- `label-studio/` *(2026-05-21 新增，用于 topic review task export / preannotation workflow)*
- `crawlee/`
- `apify-platform/`
- `bubing/`
- `irlbot/`
- `opic/` *(2026-05-22 更新，用于 OPIC / Nutch-inspired online page-importance cash capacity plan)*
- `ubicrawler/`
- `rendezvous-hashing/`
- `jump-consistent-hash/`
- `mercator/`
- `redisbloom/`
- `rocksdb-bloom-filter/`
- `xor-binary-fuse-filters/` *(2026-05-22 新增，用于 hot mutable URL-seen + sealed static filter tiering / Ribbon/Xor/Binary-fuse capacity plan)*
- `foundationdb/`
- `bigtable-hbase-cassandra-wide-rows/`
- `scylladb-cassandra-compaction/` *(2026-05-21 新增，用于 hot attempt time-window compaction / TTL policy)*
- `apache-parquet-iceberg/`
- `apache-datasketches/`
- `apache-kafka/`
- `apache-flink/`
- `apache-beam/` *(2026-05-21 新增)*
- `bullmq/`
- `amazon-sqs/`
- `temporal/`
- `sidekiq/` *(2026-05-22 新增，用于 at-least-once worker claim / idempotent result commit coverage profile)*
- `solid-queue/` *(2026-05-22 新增，用于 database-backed queue claim pressure / single-row dequeue readiness profile)*
- `kubernetes-leases/`
- `opentelemetry-prometheus/` *(2026-05-21 新增，用于 low-cardinality health / metrics label discipline)*
- `webgraph/`
- `apache-spark-graphx/` *(2026-05-21 新增，用于 link graph analytics / PageRank / component features)*
- `common-crawl-webgraphs/` *(2026-05-21 新增，用于 host/domain web graph snapshot and feature export)*
- `hyphe/`
- `vespa/`
- `mlflow-model-registry/` *(2026-05-21 新增，用于 topic scorer registry-style deployment profile)*
- `modal-active-learning/` *(2026-05-22 新增，用于 uncertainty/novelty active-learning candidate selection boundary)*
- `open-bandit-pipeline/` *(2026-05-22 新增，用于 frontier exploration policy / logged bandit feedback capacity plan boundary)*
- `mab-adaptive-scheduling/` *(2026-05-22 新增，用于 multi-armed bandit / Thompson Sampling / UCB1-inspired adaptive URL selection 边界规划)*
- `feast/` *(2026-05-23 新增，用于 frontier reward join profile / point-in-time correct export boundary；同时覆盖 frontier reward join profile / training export readiness / point-in-time correct export boundary)*
- `pgmq/` *(2026-05-20 新增)*
- `graphile-worker/` *(2026-05-20 新增)*
- `citus/` *(2026-05-20 新增)*
- `timescaledb/` *(2026-05-20 新增)*
- `clickhouse/` *(2026-05-22 新增，用于 columnar OLAP / 万亿级 attempt analytics 容量边界规划)*
- `pgvector/` *(2026-05-20 新增)*
- `surt/` *(2026-05-20 新增)*
- `tldextract/` *(2026-05-20 新增)*
- `dramatiq/` *(2026-05-20 新增)*
- `nats-jetstream/` *(2026-05-20 新增)*
- `ray/` *(2026-05-20 新增)*
- `faust-streaming/` *(2026-05-20 新增)*

### 主线 3：AI 提取 / 站点特化 / 受控自动化

- `browser-use/`
- `boilerpipe/` *(2026-05-22 新增，用于 text block density / boilerplate removal quality gate)*
- `changedetection-io/` *(2026-05-22 新增，用于 generated crawler 定期监控 change evidence / filter boundary)*
- `crawl4ai/`
- `extruct/` *(2026-05-22 新增，用于 embedded structured metadata / JSON-LD / Microdata / RDFa extraction evidence)*
- `firecrawl/`
- `stagehand/`
- `outlines/`
- `instructor/`
- `great-expectations/`
- `whylogs/`
- `unstructured/`
- `trafilatura/`
- `apache-tika/`
- `mozilla-readability/`
- `justext/`
- `readability-lxml/`
- `dragnet/`
- `scrapegraphai/`
- `airbyte/`
- `singer-spec/`
- `zyte-api/`
- `guardrails-ai/`
- `robot-framework-browser/`
- `webarena/`
- `diffbot/`
- `langextract/` *(2026-05-22 新增，用于 source-grounded structured extraction / usefulness repair pressure)*
- `playwright/`
- `openlineage/` *(2026-05-21 新增，用于 generated run / pipeline lineage vocabulary)*
- `delta-lake-cdf/` *(2026-05-21 新增，用于 change-feed / retention 边界)*
- `scrapling/` *(2026-05-21 新增，用于 selector drift / relocation repair)*
- `robula-plus/` *(2026-05-21 新增，用于 robust locator / selector repair planning)*
- `autoscraper/` *(2026-05-21 新增，用于 wrapper induction / wanted examples)*
- `portia-slybot/` *(2026-05-21 新增，用于 annotated spider / rule artifact lineage)*
- `datasketch/` *(2026-05-22 新增，用于 generated content MinHash LSH near-duplicate index capacity plan)*
- `text-dedup/` *(2026-05-22 新增，用于 generated content MinHash+LSH dedup pipeline boundary)*
- `datatrove/` *(2026-05-22 新增，用于 large-scale text deduplication / filtering pipeline boundary)*
- `dagster/` *(2026-05-21 新增，用于 generated crawler deployment profile / schedule readiness boundary)*
- `apache-airflow/` *(2026-05-22 新增，用于 deferrable operator / retry exponential backoff readiness profile for generated crawler automation requests)*
- `argo-workflows/` *(2026-05-22 新增，用于 retryStrategy / backoff policy boundary for generated crawler automation requests)*
- `celery/` *(2026-05-22 新增，用于 idempotent task / retry backoff / policy-checked retry requeue boundary for generated crawler automation requests)*
- `rq/` *(2026-05-22 新增，用于 failed job registry / bounded retry-ready requeue boundary for generated crawler automation requests)*
- `kubernetes-cronjob/` *(2026-05-22 新增，用于 generated crawler recurring schedule concurrency/deadline/history/timezone control-plane evidence)*
- `markitdown/` *(2026-05-20 新增)*
- `txtai/` *(2026-05-20 新增)*
- `colbert/` *(2026-05-20 新增)*

## 已补齐和仍可补充的候选

本轮对照后，核心参考已经按目录落到 `docs/external-project-research/`。下列项目曾是补充候选，现在均已建目录，可继续加深单项目记录并把启发落实到代码切片：

- `warcprox/`：把浏览器自动化和代理侧 WARC 写入拆开，记录 revisit/dedupe、digest、capture statistics 与 archive proxy 边界。
- `warc-revisit-records/`：补 content-addressed payload dedupe、WARC revisit record、digest index 和非运行时去重决策边界。
- `openwayback/`：补生产级 URL-time lookup、CDX access、replay rewrite、calendar/timeline UX 与 access control。
- `solrwayback/`：补 WARC 派生索引、facets、截图/图片/链接搜索，以及 archive search 到 replay 的导航模型。
- `bubing/`：补 web-scale frontier、per-host politeness queues、URL normalization、distributed crawling 与 trap resistance。
- `irlbot/`：补 large-scale crawler 的 high-fanout / spam / trap pressure 视角，把 discovery fanout 做成 compact evidence 而不是 raw URL list。
- `ubicrawler/`：补 fully distributed crawler、host assignment、consistent hashing、agent membership 与 worker ownership 边界。
- `rendezvous-hashing/`：补 HRW / name-based mapping 作为 membership-aware assignment helper 的轻量算法边界。
- `mercator/`：补 scalable crawler、URL-seen、content-seen observation、bounded memory、host locality URL checksum 与 front queues / back queues 边界。
- `redisbloom/`：补 Bloom / Cuckoo approximate membership、capacity、false positive rate 与 URL-seen 前置过滤边界。
- `rocksdb-bloom-filter/`：补 disk-backed URL-seen / SST lookup 的 Bloom filter、bits_per_key 和 storage-backed membership precheck 边界。
- `apache-kafka/`：补 mutable frontier state update stream、keyed log compaction、tombstone 和 compacted latest-value recovery 边界。
- `webgraph/`：补 compressed web graph、整数 node id、arc stream、lazy access 与 graph analytics / live frontier 解耦。
- `hyphe/`：补人工参与的主题语料构建、crawl memory、page/domain classification、crawl expansion review 与 topic boundary 审查。
- `vespa/`：补 feature logging、ranking profiles、judgments、model/version deployment、scorer version 摘要与在线评估。
- `guardrails-ai/`：补 schema-constrained generation、validator composition、validation failure repair/re-ask loop 与结构化输出晋升标准。
- `instructor/`：补 Pydantic structured output retry、validation error feedback 和 reask candidate / runtime 边界。
- `whylogs/`：补 compact data / ML profile、mergeable validation outcome summary、constraints 和 runtime monitoring 边界。
- `unstructured/`：补 typed document elements、metadata、partitioning 与 useful-information aggregate review 边界。
- `robot-framework-browser/`：补可审查 browser-action DSL、locator artifact、可回放 step plan 与 screenshots/traces failure evidence。
- `webarena/`：补 realistic web environment、task-level benchmark、functional correctness 和 generated-script version pass-rate 比较。
- `diffbot/`：补 automatic structured extraction、page-type classification、字段级 confidence / provenance 和 entity-level change tracking。
- `langextract/`：补 source-grounded structured extraction、example/schema guided output 和 provenance-first saved-information repair boundary；当前已新增 `GET /api/generated-scripts/usefulness-pressure-profile`，只读取 compact saved-information summary / validation evidence，不保存 source span、raw text 或 raw field value。
- `playwright/`：补 semantic locator、auto-waiting、trace viewer、DOM snapshot 和 browser action evidence。
- `dragnet/`：补 block-level content/non-content classification、ML boilerplate removal 与 useful-content signature 边界。
- `openlineage/`：补 generated run、frontier attempt、structured table 写入之间的 job/run/dataset lineage vocabulary，避免长期只靠 raw JSON 审计。
- `apache-beam/`：补 batch/streaming pipeline 抽象，把 profile/generate/evaluate/register、frontier compaction、topic learning、cold exports 都表达成 input dataset -> transform -> output dataset。
- `delta-lake-cdf/`：补 change feed、checkpoint/version、retention 边界，避免把千亿次 state update 永久塞进热表。
- `scrapling/`：补 selector drift、element fingerprint、adaptive relocation 和 repair evidence 边界。
- `robula-plus/`：补 robust XPath / locator 维护成本视角，强调 selector artifact 应先进入 repair plan，而不是等脚本整体重写。
- `apache-spark-graphx/`：补 graph-parallel PageRank、connected components、degree aggregation 和 Pregel-style batch features，说明 link graph 应进入离线特征快照而不是实时 claim 热行。
- `common-crawl-webgraphs/`：补 Common Crawl host/domain web graph release 和 graph statistics 边界，说明 URL edge stream、host/domain aggregate graph 和 frontier hot queue 应分层。
- `autoscraper/`：补 wanted examples -> learned scraping rule 的 wrapper-induction 路线，作为 AI 生成脚本之外的 selector/rule 中间层。
- `portia-slybot/`：补 annotated spider / visual rule artifact lineage，强调字段 selector、样例来源、人工标注和 runtime relocation 应可审查。
- `label-studio/`：补 task JSON、model prediction / preannotation、review import 和 reviewer metadata 边界，让 topic review / active learning 不只停留在内部 queue。
- `vowpal-wabbit/`：补 online learning / contextual bandit 的 logged feedback 和 policy promotion 视角；当前 topic scorer activation 有 compact branch-yield 风险面，frontier logged bandit feedback 有 `action:cost:probability` capacity / contract plan。
- `opentelemetry-prometheus/`：补 low-cardinality telemetry / label discipline；当前已把 `/health.operations_profile` 做成 compact health profile，避免 raw error text、advisory lock key、worker identity 或 URL 进入监控维度。
- `scylladb-cassandra-compaction/`：补 TimeWindowCompactionStrategy / TTL discipline；当前已把 `frontier_attempt_retention_plan` 的 hot rows 增加 `scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1`，用于表达热 attempt 行按 day/shard 时间窗口过期，而不是逐行 delete。
- `zstandard-dictionary/`：把 Zstandard dictionary builder 的样本训练、dictionary artifact、dictionary id/digest 和 data-type-specific dictionary 边界落到 capture 存储容量计划；当前已新增 `GET /api/captures/zstd-dictionary-training-plan`，只估算 dictionary artifact / mapping index / rotation policy，不训练 dictionary、不重压缩 payload。
- `datasketch/`：补 MinHash LSH、Redis/Cassandra-backed large index 和 approximate Jaccard candidate search；当前已新增 `GET /api/generated-scripts/content-near-duplicate-index-plan`，只估算 signature / LSH bucket / candidate pair index，不做 runtime LSH query 或 storage-skip。
- `text-dedup/`：补 web-scale text MinHash+LSH deduplication pipeline vocabulary，把 generated crawler 的 near-duplicate pressure 从 SimHash advisory 扩展到 retained MinHash signature index capacity plan。
- `datatrove/`：补 large-scale text filtering / deduplication pipeline boundary，提醒 WebArchiver 应把正文去重做成 compact evidence 和离线/准离线候选生成，而不是在 hot generated crawler run 里保存 raw text duplicate graph。
- `apache-airflow/`：补 deferrable operator / retry exponential backoff vocabulary；当前已新增 `GET /api/generated-scripts/automation-requests/retry-backoff-profile`，只读 classify failed generated crawler automation requests，不创建 Airflow DAG、不 retry、不 requeue、不 claim worker。
- `argo-workflows/`：补 `retryStrategy`、retry limit、retry policy 和 backoff vocabulary；当前 retry-backoff profile 只输出 compact readiness / policy evidence，不创建 Argo Workflow、不执行 crawler。
- `celery/`：补 task ack/redelivery、idempotent task、`max_retries`、`retry_backoff` 和 retry jitter vocabulary；当前已新增 policy-checked `POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue`，只允许 retry-ready failed request 回到 pending，不执行 worker。
- `rq/`：补 Job Registries / FailedJobRegistry vocabulary；当前已新增 `POST /api/generated-scripts/automation-requests/retry-requeue-ready`，对 failed request registry 做 bounded `SKIP LOCKED` scan，只把 retry-ready rows 回到 pending，不执行 worker。

仍可继续补充的方向不是“列更多名字”，而是把已建目录转成更具体的实现决策：ready queue 的后台维护、worker ownership、WARC proxy 集成、CDX/SURT index、URL-seen store、AI 抽取质量 gates 和 generated-script repair loop。

## 2026-05-20 新增（Postgres 原生扩展 / 跨机器 worker / URL 规范化 / 现代 LLM 抓取）

- `pgmq/`：把 SQS 式 visibility timeout、archive 表、partitioned queue 全部封装在 Postgres 内部，是 `frontier_ready_queue` 演进的最直接参照。
- `graphile-worker/`：PostgreSQL-backed job queue，给 ready queue 的 at-least-once、LISTEN/NOTIFY、hot jobs table sizing 和完成后清理边界提供轻量参照。
- `citus/`：Postgres-compatible 水平分片；为 10^9 URL / 10^11 capture 准备 distribution column + colocation group 设计纪律。
- `timescaledb/`：hypertable + compression policy + continuous aggregate，append-heavy 表（attempts/captures/observations）的 in-DB 冷热分层与滚动聚合。
- `pgvector/`：在同一 Postgres 内存放 embedding，给 topic relevance v2 与 near-duplicate page detection 留接口。
- `surt/`：sort-friendly URI reordering，把 host 反转后 CDX 风格 prefix scan 自然成立；与外部 WARC 生态互操作的最低门槛。
- `tldextract/`：Mozilla Public Suffix List 感知的 eTLD+1 提取，修正 `*.co.uk` / `*.github.io` 错配 HostBudget 的 bug。
- `dramatiq/`：现代 Python task queue，配 RateLimiter / WindowRateLimiter，给跨进程 fetch worker 与 trial worker 派发提供 production-ready 模型。
- `nats-jetstream/`：单 binary 提供 stream + KV + object store + work queue，是跨区 / 多节点 frontier handoff 候选。
- `ray/`：跨机器 actor-per-host 模型，是 `HostBudgetState` 在分布式语义下的对应。
- `faust-streaming/`：Kafka stream + RocksDB-backed table，是 compacted log + materialized table 的概念参照。
- `markitdown/`：HTML/PDF/DOCX/image/audio -> Markdown，提供 LLM-friendly 统一表示，作为 generated-script 可选保存形态。
- `txtai/`：embeddings DB + hybrid (BM25 + dense) + metadata filter，topic relevance / search v2 的 API 参照。
- `colbert/`：late-interaction MaxSim retrieval，长 page 命中主题更可靠的 token-level 信号。

## 2026-05-21 新增（pipeline lineage / change feed / selector drift）

- `openlineage/`：以 `Job` / `Run` / `Dataset` 词汇统一 generated scripts、frontier attempts、structured table 写入和 cold exports 的 lineage summary；本轮已在 generated run serialization 增加 compact `pipeline_lineage_summary`，不返回 raw URL 或 raw field value。
- `apache-beam/`：以 `Pipeline` / `PCollection` / `PTransform` 词汇统一 batch 与 streaming 派生任务；当前作为 generated run stage graph 的 vocabulary，不引入 Beam runtime。
- `delta-lake-cdf/`：以 change feed + retention 约束提醒 frontier state update 不能无限保留在热表；当前已映射到 `GET /api/frontier/checkpoint-recovery-readiness-profile` 的 replay-tail readiness evidence，但仍不 materialize CDF table、checkpoint writer 或 recovery executor。
- `scrapling/`：以 adaptive selector relocation 提醒 generated crawler 要记录 selector artifact、DOM fingerprint、relocation confidence 和 repair evidence；当前先作为 repair loop 后续切片。
- `robula-plus/`：以 robust XPath locator generation 提醒 generated crawler 的长期维护成本主要来自 selector 漂移；当前已把 selector drift 接入 generated repair plan，输出 `selector_drift` repair batch。

## 2026-05-21 追加（graph analytics / wrapper induction）

- `apache-spark-graphx/`：把 WebGraph / `topic_link_edges` 之后的“如何用图”具体化为 PageRank、connected components、degree aggregation 和 graph snapshot feature；本项目后续应离线计算 compact graph features，再把 host authority / trap component / branch community yield 等小特征供 frontier ranking 使用。
- `autoscraper/`：以 wanted examples 学习 scraping rules，提醒 Generated Spec v1 可以进一步引入样例诱导 selector artifact，不必总是直接生成 Python。
- `portia-slybot/`：以 annotated spider 说明人工标注、LLM 推断、样例诱导和 runtime relocation 都应统一落成可审查 extraction rule artifact。

## 2026-05-21 追加（operator review / active learning）

- `label-studio/`：把 topic frontier review queue 映射为 task export：`data` 保存 URL/URL id/review reason，`predictions` 保存当前 scorer 的 suggested label、score 和 model version，`meta` 保存 compact score evidence；当前已新增 bounded task export、显式 annotation import endpoint，以及 generated crawler `GET /api/generated-scripts/learning-export-readiness-profile`，用于把 recent run compact learning rows 做 export readiness review，不做 Label Studio API sync、远程 annotation pull、runtime export job 或 raw payload export。
- `vowpal-wabbit/`：以 contextual bandit / logged feedback 思路提醒 focused crawler 的 scorer promotion 不能只看训练报告；当前已新增 `GET /api/topic-review/scorer-promotion-risk-profile`，把 activation decision、parameter drift、false-positive regression 和 branch yield 汇总成只读 promotion risk profile。

## 2026-05-21 追加（WACZ build manifest / fixity boundary）

- `bagit/`：借鉴 RFC 8493 的 payload manifest / tag manifest 分层，把多 capture WACZ build manifest plan 先做成 metadata-only 组件边界。当前已新增 `GET /api/captures/wacz-multi-capture-build-manifest-plan`，返回 `manifest-sha256.txt` / `tagmanifest-sha256.txt` 命名和 WACZ 组件清单，但不读取 payload bytes、不返回 raw URL 或 artifact path。

## 2026-05-21 追加（graph feature snapshot runtime boundary）

- `common-crawl-webgraphs/`：把 Common Crawl host/domain web graph 与 WebArchiver 的 `topic_link_edges` 接起来。本轮新增 `build_topic_graph_feature_snapshot()` 和 `GET /api/topic-review/topic-graph-feature-snapshot`，只返回 URL-ID 级 bounded graph feature preview，不返回 raw URL，不做 PageRank / connected components，也不影响 live frontier ranking。

## 2026-05-23 追加（frontier reward training snapshot manifest）

- `feast/` + `open-bandit-pipeline/`：在 frontier reward training export readiness 之后，新增 `GET /api/topic-review/frontier-reward-training-snapshot-manifest-plan`，把 future logged-bandit reward training export 的 decision-day/shard manifest、source watermark、point-in-time cutoff、checkpoint interval 和 content digest requirement 固定为 metadata-only contract；它不写 snapshot、不建 Delta table、不导出 rows、不做 OPE 或训练。

## 2026-05-23 追加（tier-aware corpus 分层 + content-defined chunk dedupe 候选）

- `clueweb22/`：把 ClueWeb22 的 10B 文档 B/A/L tier 模型映射为 WebArchiver 的 tier readiness 计划边界。tier-B 为默认低成本证据，tier-A 增加 DOM/结构化/链接图证据，tier-L 增加 screenshot/render visual feature/模型注解。每个 tier 是 additive，不取代低 tier 证据；tier 升级应由 frontier 主题命中、host budget 和 generated script 共同驱动，而不是 default-on。当前作为研究条目记录，不引入新的 portable_format runtime 切片。
- `restic/`：把 content-defined chunking (Rabin fingerprint, 平均 512 KiB)、SHA-256 chunk id、~16 MiB pack file 和 append-only repo 模型映射为 WebArchiver payload chunk dedupe + 小对象打包候选。CDC 与 `warc-revisit-records/` 互补（前者识别局部 chunk dedupe，后者识别整响应 digest dedupe），与 `zstandard-dictionary/` 互补（chunk -> zstd-with-dictionary -> pack），与 `seaweedfs/` / `apache-ozone/` 互补（pack file 才是后端实际 PUT 单元）。当前作为研究条目记录，不引入运行时切 chunk、不写 pack file、不替换 WARC 写入路径。

## 2026-05-23 追加（user-curated lightweight / anti-SEO search engine 对照）

- `mwmbl/`：把 Mwmbl 的社区策展 + browser-extension push frontier + tiny-pages compact index + user-edit ranker curation 模型映射为 WebArchiver 主线 2 的 *user-driven frontier 来源* + *compact search index design* + *no-LLM-hard-dependency* 候选参照。与 `yacy/`、`hyphe/`、`label-studio/` 一起构成 user-curation 对照组。当前作为研究条目记录，不引入 browser extension、不把 user curation 通道接到 saved_record、不纳入 tiny-pages 索引格式。
- `marginalia-search/`：把 Marginalia 的 reverse-PageRank + JS-heaviness / ad-density / referral-spam penalty + hand-rolled binary index + 单 operator home-server deploy 模型映射为 WebArchiver frontier ranking 的 *anti-SEO negative quality signals* + *single-operator deploy baseline* + *可审计 ranker changelog* 候选参照。与 `ache/`、12.95am bandit plan、12.95aj topic-velocity plan 互补。当前作为研究条目记录，不引入 Java、不自写 binary index、不照抄 reverse-PageRank。

## 2026-05-21 追加（operations telemetry / label discipline）

- `opentelemetry-prometheus/`：把 `/health.operations_profile.profile=opentelemetry-prometheus-inspired-api-health-operations-profile-v1` 定成低基数运营 profile；当前聚合 `task_status_counts`、`error_type_counts`、advisory lock skip/acquired counts，并用 `low_cardinality_fields_only`、`not_raw_error_text`、`not_raw_advisory_lock_keys`、`not_worker_identity` 和 `not_raw_urls` 明确 monitoring/alerting 不消费 raw runtime 值。

## 2026-05-22 追加（PREMIS preservation event ledger）

- `archivematica/`：把 Archivematica / PREMIS 的 object、event、agent、rights metadata 和 PREMIS-in-METS evidence 映射为 `GET /api/captures/preservation-event-log-capacity-plan` 的只读 append-only preservation event ledger capacity / contract plan；当前只规划 `event_row_shape`、`event_type_registry`、`agent_registry`、`daily_event_window` 和 `event_day_plus_object_digest_prefix` sharding，不写 full PREMIS store、METS、format registry、rights system 或 runtime event writer。

## 2026-05-22 追加（artifact object lock readiness）

- `s3-object-lock/`：把 AWS S3 Object Lock / MinIO Object Retention 的 retention period、legal hold、governance mode、compliance mode 和 WORM vocabulary 映射为 `GET /api/captures/artifact-storage-object-lock-readiness-profile` 的只读 readiness profile；当前只汇总 `backend_retention_capabilities`、`object_lock_supported`、`application_delete_gate_source=artifact_storage_deletion_plan_and_approval_status`、`minimum_age_seconds` / `blocked_retention_keys` 和不含 artifact paths 的 `reference_coverage`，不配置 object lock、不验证 WORM、不写 legal hold、不执行 retention policy 或删除。

## 2026-05-22 追加（worker claim / result commit idempotency profile）

- `sidekiq/`：把 Sidekiq 的 at-least-once retry、idempotent job 和 transactional side effect 经验映射为 `GET /api/frontier/ready-queue/worker-commit-profile` 的只读 operator profile；当前只采样 `frontier_ready_queue` claimed rows 和 recent terminal `frontier_attempts`，汇总 `worker_claim_coverage`、`result_commit_coverage` 和 `idempotency_contract`，不 claim ready row、不 tick worker、不续约 lease、不写 result commit，也不返回 raw URL、raw worker identity 或 raw commit key。

## 2026-05-22 追加（generated crawler retry-backoff readiness）

- `apache-airflow/`：把 deferrable operator 的等待不占 worker slot 边界，以及 retry delay / exponential backoff vocabulary，映射为 `GET /api/generated-scripts/automation-requests/retry-backoff-profile` 的只读 failed request readiness profile。
- `argo-workflows/`：把 `retryStrategy`、`limit`、`retryPolicy` 和 `backoff` vocabulary 映射为同一 `airflow-argo-inspired-generated-crawler-automation-request-retry-backoff-profile-v1` policy contract；当前只读输出 `retry_status_counts`、`retry_ready_count`、`retry_waiting_count`、`retry_exhausted_count`、`manual_review_required_count`、`backoff_bucket_counts` 和 bounded `retry_candidate_profiles`，不 retry、不 requeue、不 claim request、不创建 workflow、不执行 crawler。

## 2026-05-22 追加（generated crawler policy-checked retry requeue）

- `celery/`：把 Celery task ack/redelivery、idempotent task、`max_retries`、`retry_backoff` 和 retry jitter vocabulary 映射为 `POST /api/generated-scripts/automation-requests/{request_id}/retry-requeue`。当前只允许 `retry_status=retry_ready` 的 failed request 变回 pending，并保留 `claim_count`；`retry_waiting`、`retry_exhausted` 和 `manual_review_required` 只返回 compact refusal，不 commit、不 mutation、不启动 worker 或 crawler。

## 2026-05-22 追加（generated crawler bounded retry-ready requeue）

- `rq/`：把 RQ Job Registries / FailedJobRegistry 的 failed job view 映射为 `POST /api/generated-scripts/automation-requests/retry-requeue-ready`。当前按 `request_status=failed`、可选 `automation_kind`、`limit` 和 retry policy 做 bounded `SKIP LOCKED` scan，只 requeue `retry_ready` rows；`retry_waiting`、`retry_exhausted` 和 `manual_review_required` rows 进入 `refused_request_profiles`，不 commit、不 mutation、不启动 worker 或 crawler。
- `sidekiq/`：把 retry / dead-set operator vocabulary 补充到 generated crawler retry gate；当前 endpoint 明确不是 Sidekiq retry daemon、bulk retry all、worker fetch 或 crawler executor，limitations 包含 `bounded_retry_requeue_ready`、`not_background_retry_worker`、`not_bulk_redrive` 和 `claim_token_hash_not_returned`。

## 2026-05-21 追加（hot attempt compaction / TTL policy）

- `scylladb-cassandra-compaction/`：把 ScyllaDB / Apache Cassandra 的 TimeWindowCompactionStrategy 与 TTL workload discipline 映射到 crawl attempt 热表；当前 `GET /api/frontier/attempt-retention-plan` 返回 `hot_attempt_compaction.profile=scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1`，storage hint 为 `time_window_compaction_with_ttl`，目标是 `drop_expired_time_windows_without_row_by_row_delete`，limitations 包含 `not_runtime_compaction_policy`。

## 优先阅读顺序

如果只想先看最有价值的参考：

1. `browsertrix-crawler/`：最接近高保真浏览器归档。
2. `brozzler/`：最适合给 browser-based crawl、warcprox/WARC capture 和 job-level browser policy 定边界。
3. `pywb/`：最接近“证据层”和“回放层”解耦。
4. `memento/`：最适合给 Wayback-like replay 的 URI-M、TimeGate、TimeMap 和 HTTP header 边界定型。
5. `replayweb-page/`：最适合给 WACZ export、browser-side replay 和 embedded replay adapter 定边界。
6. `wacz/`：最适合给 WACZ package components、CDXJ index、pages manifest 和 datapackage manifest 定边界。
7. `bagit/`：最适合给多 capture WACZ build manifest 的 payload manifest、tag manifest 和 checksum/fixity 边界定型。
8. `outbackcdx/`：最适合给 Wayback-like capture lookup、CDX/CDXJ index 和 replay query 边界定型。
9. `common-crawl/`：最适合给 WARC/WAT/WET、URL index 和派生 corpus 格式定边界。
10. `warcio/`：最适合给真实 WARC writer / reader、stream record IO 和 digest/header 验证定边界。
11. `warc-revisit-records/`：最适合给 content-addressed payload dedupe、WARC revisit record、digest index 和非运行时去重决策边界定型。
12. `archivematica/`：最适合给 PREMIS Object / Event / Agent / Rights preservation metadata、event/agent evidence 和 append-only audit ledger row contract 定边界；当前已新增 `GET /api/captures/preservation-event-log-capacity-plan` 作为只读 capacity / contract plan。
13. `s3-object-lock/`：最适合给 artifact retention readiness、object-lock capability、legal hold vocabulary 和 application delete gates 定边界；当前已新增 `GET /api/captures/artifact-storage-object-lock-readiness-profile`，只读汇总后端声明能力与 deletion plan / approval / minimum-age gate。
14. `sidekiq/`：最适合给 frontier worker at-least-once / idempotent result commit contract 定边界；当前已新增 `GET /api/frontier/ready-queue/worker-commit-profile` 观察 `frontier_ready_queue_and_frontier_attempts` 的 worker claim evidence 与 result commit ledger coverage。
10. `scrapy/`：最适合给 Python 侧调度边界定型。
11. `apache-nutch/`：最适合给 CrawlDb、FetchSchedule、AdaptiveFetchSchedule、refetch interval 和 URL lifecycle 定边界。
12. `crawler-commons/`：最适合把 robots + sitemap 解析做成 scheduler policy 原语，补 sitemap URL / sitemap index / lastmod / priority hint 边界。
13. `google-robotstxt/`：最适合把 robots allow/disallow 与 crawl-delay/request-rate hint 做成 scheduler-owned evidence。
15. `tantivy/`：最适合给 indexed text 和 bounded stored fields 分离、schema-driven search document storage 边界定型。
16. `opensearch/`：最适合给 query/filter 分离、`bool.filter`、facets / aggregations 和 keyword/raw field 边界定型。
16. `apache-solr-deduplication/`：最适合给 search index signature field、near duplicate evidence 和 `overwriteDupes=false` 的非破坏式去重边界定型。
17. `ache/`：最适合给 focused crawling、topic relevance、link classifier、DOM context 负向证据和运行中学习补模型。
18. `frontera/`：最适合把 frontier 从 runner 函数提升成独立服务边界，并把 worker 发现的链接证据作为 scheduler-owned metadata 处理。
19. `river/`：最适合给 online learning、stream metrics、concept drift 和 scorer auto-activation gate 定边界。
20. `evidently/`：最适合给 current/reference data drift monitoring、prediction drift 和 compact label-stream profile 定边界。
20. `hyphe/`：最适合给 human-in-the-loop web corpus、topic boundary 和 crawl expansion review 定边界。
21. `vespa/`：最适合给 ranking profiles、feature logging、model/version deployment 和 online evaluation 定边界。
22. `crawlee/`：最适合给现代深爬、会话、请求队列和 `queue_policy` 补齐模型。
23. `norconex/`：最适合给 incremental crawling、HTTP validator、document processor 和 committer lineage 定边界；当前已新增 `GET /api/captures/http-validator-coverage-profile` 作为只读 ETag / Last-Modified / HTTP 304 / payload digest coverage profile，不执行 conditional fetch 或 adaptive scheduler mutation。
24. `yacy/`：最适合给 crawler + search index + ranking 的完整搜索引擎式控制面定边界。
24. `irlbot/`：最适合给 large-scale crawler 的 high-fanout、spam/trap pressure 和 compact discovery evidence 定边界。
25. `opic/`：最适合给 link graph-derived online page importance、cash propagation、no-full-link-matrix frontier priority signal 定边界；当前已新增 `GET /api/frontier/opic-cash-capacity-plan` 作为只读 OPIC cash capacity / contract plan。
26. `ubicrawler/`：最适合给 fully distributed frontier 的 host assignment、partition evidence、consistent hashing 和 worker ownership 边界定型。
27. `rendezvous-hashing/`：最适合给 worker membership、ring version、HRW owner selection 和 minimal churn 边界定型。
28. `jump-consistent-hash/`：最适合给 worker / shard membership 变化时的 movement rate、minimal-memory assignment 和 rebalance diagnostic 定边界。
29. `mercator/`：最适合给 scalable crawler 的 URL-seen、content-seen observation、bounded memory、host locality URL checksum 和 front/back queue 边界定型。
30. `redisbloom/`：最适合给十亿级 URL-seen approximate membership 的 capacity / false positive rate / shard sizing 定边界。
31. `rocksdb-bloom-filter/`：最适合给 disk-backed URL-seen lookup 加速、`bits_per_key` 和 SST/prefix Bloom filter 边界定型。
32. `apache-datasketches/`：最适合给十亿级 frontier 的 approximate cardinality estimate、HLL `lgK` sizing 和 mergeable shard sketch 定边界。
33. `apache-kafka/`：最适合给 mutable frontier state update stream、keyed log compaction、tombstone 和 compacted latest-value recovery 边界定型。
34. `apache-flink/`：最适合给 frontier state checkpoint、bounded replay tail、source offset / update sequence 和 failure recovery 边界定型。
35. `webgraph/`：最适合给十亿级 URL / link graph 的 compact node identity、arc stream、lazy access 和离线图分析定边界。
29. `crawl4ai/`：最接近“深爬 + 结构化提取 + LLM”一体化。
29. `browser-use/`：最适合给“AI 生成脚本”补 browser action plan、custom tools 和 structured output 边界。
30. `stagehand/`：最适合给“AI 生成脚本”改造成“动作 IR”。
31. `outlines/`：最适合给 Generated Spec / IR 的 constrained structured generation、JSON Schema/Pydantic、regex 和 CFG 约束定边界。
32. `instructor/`：最适合给 Generated Spec / generated crawler repair loop 的 structured output retry feedback、validation error reask 和 raw completion 边界定型。
32. `great-expectations/`：最适合给 generated-script benchmark acceptance 补声明式数据质量 expectation 和 validation result 边界。
33. `trafilatura/`：最适合给正文抽取、boilerplate removal 和 WET-like 派生文本补边界。
34. `apache-tika/`：最适合给正文抽取、metadata extraction、language metadata 和可选多格式 parser backend 定边界。
35. `mozilla-readability/`：最适合给 reader-mode 主体内容、metadata 和 readerability 预检查补边界。
36. `justext/`：最适合给 paragraph-level boilerplate removal 和 stoplist/language 配置补边界。
37. `readability-lxml/`：最适合给 Python 侧 article summary/main-body extractor 的 optional runtime 方向补边界。
38. `dragnet/`：最适合给 useful-content signature、block-level boilerplate classification 和正文去重边界补证据。
39. `datasketch/`：最适合给 generated crawler saved content 的 MinHash LSH signature index、bucket entry 和 near-duplicate candidate pair sizing 定边界；当前已新增 `GET /api/generated-scripts/content-near-duplicate-index-plan` 作为只读 capacity / contract plan。
40. `text-dedup/`：最适合给 useful-text MinHash+LSH dedup pipeline、candidate generation 和非运行时 storage-skip 边界定型。
41. `datatrove/`：最适合给 large-scale text filtering / deduplication pipeline、signature artifact 和窗口化重建边界定型。
42. `webarena/`：最适合给 AI 生成爬虫补任务级 benchmark、functional correctness gate 和失败动作证据。
43. `diffbot/`：最适合给 AI 结构化抽取补字段级 confidence、provenance 和 page-type/schema selection。
44. `langextract/`：最适合给 generated crawler saved-information usefulness repair 补 source-grounded extraction、example/schema guided output 和 compact provenance failure signals。
45. `playwright/`：最适合给 browser-action IR 补 semantic locator、auto-waiting 和 trace-based evidence。
46. `airbyte/`：最适合给“生成代码”升级成“声明式 spec + runtime”。
47. `singer-spec/`：最适合给 saved record primary key、replication key、STATE 和 compact record identity evidence 定边界。

## 总体结论

从外部项目看，WebArchiver 最有潜力的方向不是做成另一个通用爬虫框架，而是把三条线真正接起来：

- 用 Browsertrix / Brozzler / pywb / Memento / ReplayWeb.page / WACZ / OutbackCDX / Heritrix / Common Crawl / warcio / SURT 的思路，把"归档证据"和"browser capture policy / 回放解释 / URI-M headers / CDXJ lookup / package components / 派生 corpus 格式 / 跨 archive 互操作 key"分层做实。
- 用 Scrapy / Crawlee / Nutch / StormCrawler / Crawler-Commons / Google robotstxt / Lucene / OpenSearch / Apache Solr deduplication / ACHE / Frontera / River / UbiCrawler / Mercator / RedisBloom / RocksDB Bloom filter / WebGraph / pgmq / Citus / TimescaleDB / Dramatiq / NATS JetStream / Ray / Faust-streaming / tldextract 的思路，把 frontier、host budget、URL state、robots+sitemap policy、search index、query/filter 分离、facets / aggregations、signature field / near duplicate evidence、topic relevance、link prediction、DOM context evidence、online learning drift guard、distributed host partition、host-locality URL identity、URL-seen approximate membership capacity、compressed link graph、Postgres-native message queue、水平分片、append 表冷热分层、跨机器 actor、跨区 stream、公共后缀感知的 apex 推断 和 worker stage 拆清楚。
- 用 Crawl4AI / browser-use / Stagehand / Outlines / Great Expectations / Trafilatura / Apache Tika / Mozilla Readability / jusText / readability-lxml / Dragnet / WebArena / Diffbot / Playwright / Airbyte / Zyte API / MarkItDown / txtai / ColBERT 的思路，把"AI 生成 Python 脚本"逐步演进成"声明式规则 + 受控动作 + custom tools + constrained structured output + 声明式质量门禁 + functional correctness benchmark + 字段级 confidence/provenance + browser-action trace evidence + 可审计正文抽取、useful-content signature 与 metadata extraction + 统一 Markdown 表示 + hybrid (BM25 + dense + late-interaction) topic relevance + 受限 runtime + 审核晋升"。

这也是本目录所有单项目文档的主线。
