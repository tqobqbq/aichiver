# crawler4j

## 基本信息

- 类型：开源 Java web crawler library
- 主线归属：主线 2
- GitHub：<https://github.com/yasserg/crawler4j>
- 官方资料：项目 README / examples
- GitHub stars：公开 star 数较高，本轮不依赖具体数值

## 公开资料里的实现框架细节

- crawler4j 把 crawler class 和 controller class 分开：crawler 覆盖 `shouldVisit()` / `visit()`，controller 配置 seeds、storage folder 和 crawler thread count。
- `CrawlConfig` 暴露 crawl depth、maximum pages、binary content、proxy、resumable crawling 和 user-agent 等运行参数。
- politeness 是一等配置项：项目 README 说明默认会在请求之间等待，并通过 `crawlConfig.setPolitenessDelay(politenessDelay)` 调整；本项目把这个 operator contract 记为 `CrawlConfig.setPolitenessDelay()` vocabulary。
- 支持 `setResumableCrawling(true)`，说明长时间 crawl 的中断恢复应进入控制面，而不是只依赖进程内状态。
- `RobotstxtServer` / `RobotstxtConfig` 是 controller 侧组件，说明 robots policy 不应散落在页面处理逻辑里。

## 与 WebArchiver 的相同点

- 都需要把 URL 是否访问的判断与抓取后处理分开。
- 都需要 operator 能配置 politeness、depth / scope、user-agent、代理和恢复策略。
- WebArchiver 已有 host budget、robots policy evidence、ready queue claim 和 stale lease reclaim，可承接 crawler4j 的简洁控制面经验。

## 与 WebArchiver 的关键差异

- crawler4j 是单机/库式 Java crawler，不提供 WebArchiver 的归档证据、replay、topic learning 或 generated crawler governance。
- crawler4j 的 politeness delay 是固定参数；WebArchiver 还需要结合 Scrapy AutoThrottle 式 latency、robots crawl-delay、branch yield 和 topic value 做可审计 pacing。
- crawler4j 不解决十亿 URL / 千亿 attempt 下的 compact state sizing；WebArchiver 需要先估算 host-slot state、claim check 和 refill 事件成本。

## 对本项目的启发

- fixed politeness delay 是最容易理解和审计的 operator contract，应作为 token-bucket / adaptive pacing 的下限，而不是被学习策略绕过。
- host politeness state 应按 host hash / scheme / crawl policy scope 保存 compact row，不保存 raw URL。
- 对十亿级 frontier，不能为每个 host 做高频全量 periodic refill；应采用 lazy refill，在 claim 或读取 host state 时根据 `last_refill_at` 推导 token。
- resumable crawler 的经验说明 host-slot state、ready row 和 attempt/lease/result commit 必须分层，避免恢复时把 in-flight、cooldown 和 URL lifecycle 混在一起。

## 本轮已落地

- 新增 `scheduler.url_identity.frontier_host_politeness_token_bucket_plan()`。
- 新增 HTTP `GET /api/frontier/host-politeness-token-bucket-plan?expected_active_host_count=10000000&expected_fetches_per_second=1000000&target_concurrency_per_host=1.0&minimum_delay_ms=1000&average_latency_ms=1000&max_tokens_per_host=4&average_state_row_bytes=160&shard_count=4096&refill_interval_seconds=60`。
- profile 为 `scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1`，`pacing_model=host_slot_token_bucket_with_lazy_refill`。
- plan 对照 Scrapy AutoThrottle download slots、Heritrix politeness delay、crawler4j `setPolitenessDelay()`、BUbiNG per-host politeness 和 Mercator front/back queues，估算 host state bytes、effective per-host fetch rate、需要同时可抓的 host 数、token debits、lazy refill evaluations、periodic refill anti-pattern、claim state bytes/day 和 per-shard pressure。
- `state_row_shape` 只保存 host hash、scheme、policy scope、token/refill/cooldown/latency/yield/robots/status 这类 compact 字段，不保存 raw host 或 raw URL。
- limitations 明确 `capacity_plan_only`、`not_runtime_token_bucket`、`not_autothrottle_controller`、`not_host_budget_mutation`、`not_ready_queue_claim_gate`、`not_robots_fetcher`、`not_worker_lease`、`raw_hosts_not_returned` 和 `raw_urls_not_returned`。

## 建议优先借鉴

1. 把 politeness delay 作为清晰、可审计、可恢复的 operator contract。
2. controller / crawler / robots / storage folder 分层，避免站点脚本承担平台策略。
3. resumable crawling 的控制面思路可用于后续 worker recovery 和 host-slot state checkpoint。

## 参考资料

- <https://github.com/yasserg/crawler4j>
