# Crawler-Commons

## 基本信息

- 类型：开源 web crawler 共享组件库
- 主线归属：主线 2
- GitHub：<https://github.com/crawler-commons/crawler-commons>
- API 文档：<https://crawler-commons.github.io/crawler-commons/0.7/crawlercommons/sitemaps/SiteMapParser.html>
- 协议对照：<https://www.sitemaps.org/protocol.html>

## 为什么纳入

- WebArchiver 已有 `scheduler/robots.py`；本轮补齐同级的 sitemap discovery 原语，并继续把 sitemap URL candidates 接入 frontier 事实层。
- 搜索引擎式 crawler 不能只靠页面内链接扩张；sitemap 和 sitemap index 是站点主动暴露 URL、`lastmod` 和局部优先级的重要入口。
- Crawler-Commons 把 robots、sitemaps、URL frontier 等能力做成 crawler 共享组件，正好适合作为 WebArchiver 调度层的边界参考。

## 公开资料里的实现框架细节

- Crawler-Commons 项目定位是复用 common web crawler functionality，公开 topic 覆盖 `robots-txt`、`sitemaps` 和 web crawler。
- `SiteMapParser` 支持以 sitemap URL 和内容 bytes 解析 sitemap，并区分 `SiteMap` 与 `SiteMapIndex`。
- 解析器支持 XML sitemap、sitemap index、text sitemap、gzip、RSS/Atom 等多种输入形态。
- `SiteMapParser` 的 strict 模式会拒绝不在 sitemap base URL 下的 URL，这与 Sitemaps 协议的 sitemap file location 约束一致。
- API 中保留 `lastMod`、`changeFreq`、`priority` 等 per-URL hints，可直接作为 recrawl / frontier priority 的输入。

## 与 WebArchiver 的相同点

- 都需要把 crawler policy 原语从具体脚本里拆出来。
- 都需要把 robots/sitemap 这类站点级信号变成调度层可审计输入。
- 都需要避免站点特化脚本绕过平台统一 frontier 和 politeness。

## 与 WebArchiver 的关键差异

- Crawler-Commons 是 Java 共享库，不提供 WebArchiver 的归档证据、回放、topic learning、AI generated spec 或 route package 治理。
- Crawler-Commons 的 sitemap parser 是成熟通用实现；WebArchiver 当前只先补 Python 标准库最小解析原语。
- WebArchiver 本轮已把已解析的 sitemap URL candidates 接入 `TopicFrontierState` 和 `FrontierLearningEvent`；更完整的 host budget 调度、topic scorer 重排和递归 sitemap 下载仍属于后续运行层能力。

## 对本项目的启发

- `scheduler/robots.py` 旁边应有 `scheduler/sitemaps.py`，让 sitemap discovery 成为 platform-owned scheduler primitive，而不是 AI 脚本私有逻辑。
- sitemap URL entries 应保留有效的 `lastmod`、`changefreq`、`priority` 和 strict scope warning；非法 `lastmod`、`changefreq` / `priority` 也应记录 warning，后续才能解释某个 URL 为什么被加入、提权或丢弃 hint。
- `changefreq` 是站点声明的 crawl hint，不是调度命令；WebArchiver 可以把有效值保守映射为 `revisit_hint`，供后续 `refetch_policy` 消费，但仍必须接受 topic relevance、host budget 和 branch yield 约束。
- sitemap index 应作为递归发现入口，但每个 child sitemap 只应记录 `loc` / `lastmod`，用于增量刷新；child sitemap scope 按协议采用 same-site sitemap index scope，即同 scheme + 同 host 约束，不复用 URL entry 的目录前缀约束；误放在 child sitemap 上的 URL 级 `changefreq` / `priority` 不应成为 frontier hint。
- text sitemap 只能提供 URL 列表，不应伪装出 priority / recrawl hint。
- robots.txt 中的 `Sitemap:` 声明应作为 sitemap discovery 入口；它可以指向跨 host sitemap，但仍只应先作为待审计的 sitemap ref，不直接绕过 frontier policy。
- sitemap 协议的同 scheme、同 host、同目录前缀约束应默认启用；跨 host sitemap 只有在 robots.txt 明示信任后再扩展。

## 本轮落地

- 新增 `src/webarchiver/scheduler/sitemaps.py`。
- 新增 `ParsedSitemap` 和 `SitemapUrlEntry`，解析 XML `urlset`、XML `sitemapindex`、text sitemap、RSS feed 和 Atom feed。
- `parse_sitemap()` 支持 gzip sitemap body 解压，可通过 `.gz` URL、gzip content type 或 gzip magic bytes 识别压缩输入。
- gzip 解压失败会返回 `ParsedSitemap(kind="invalid")` 和 `invalid gzip sitemap body` warning，而不是让调度层解析抛异常。
- XML sitemap body 开头的 UTF-8 BOM 会在解析前移除，避免有效 XML 被误判为 text sitemap。
- URL entry 会保留有效的 `lastmod`、`changefreq`、`priority`，把 `priority` 映射为 0-100 的 `priority_hint`，并把 `changefreq` 保守派生为 `revisit_hint`：`always` / `hourly` -> `rapid`，`daily` / `weekly` -> `normal`，`monthly` / `yearly` -> `slow`，`never` -> `rare`。
- 缺少 `loc` 的 XML URL entry 会记录 `ignored sitemap url entry without loc` warning，避免 sitemap 结构问题静默消失。
- 非法 `lastmod` 会记录 `ignored invalid sitemap lastmod` warning，不会变成 recrawl hint。
- 非法 `changefreq` 会记录 `ignored invalid sitemap changefreq` warning；非数字、non-finite priority 或越界 `priority` 会记录 `ignored invalid sitemap priority` warning，并且不会生成 `priority_hint`。
- sitemap index child ref 只保留 `loc` / `lastmod`，允许同 scheme + 同 host 但不同目录的 child sitemap；缺少 `loc` 的 child sitemap 会记录 `ignored sitemap index entry without loc` warning；如果 child sitemap 上出现 URL 级 `changefreq` / `priority`，会记录 `ignored sitemap index changefreq` / `ignored sitemap index priority` warning。
- RSS/Atom entry 会保留 link URL 和 `pubDate` / `updated` / `published` 派生的 `lastmod`，但不会伪造 `priority_hint`；缺少 link 的 feed entry 会记录 `ignored RSS sitemap item without link` / `ignored Atom sitemap entry without link` warning。
- 同一个 sitemap/feed body 内重复 URL 会稳定去重，保留第一次出现的 hints，避免后续 frontier enqueue 生成重复候选。
- 默认丢弃不满足 sitemap location scope 的 URL，并记录 warning。
- 新增 `parse_robots_sitemaps()`，从 robots.txt body 中提取大小写不敏感的 `Sitemap:` 绝对 HTTP(S) URL refs，会剥离 whitespace-prefixed inline comments，去重并记录空值、相对 URL 和非 HTTP(S) URL warnings。
- 新增 `src/webarchiver/sitemap_frontier_ingest.py`，把已解析 `ParsedSitemap.urls` 转为共享 URL ingest、`TopicFrontierState` 候选和 `sitemap_url_discovered` frontier learning event。
- sitemap entry 的 `priority_hint` 只会提升 `TopicFrontierState.priority_score`，不会伪造成 `topic_score`；`lastmod`、`changefreq`、`revisit_hint`、`priority`、`priority_hint`、parser kind 和 parser warnings 会进入 `metadata_json.sitemap_discovery` / learning event evidence，便于后续解释调度来源。
- 当前仍没有做网络下载或递归 sitemap index 调度；这些留给后续切片。

## 2026-05-23 追加落地：sitemap refresh capacity plan

- 新增 `scheduler.sitemaps.sitemap_refresh_capacity_plan()` 和 `GET /api/frontier/sitemap-refresh-capacity-plan`，返回 `crawler-commons-inspired-sitemap-refresh-capacity-plan-v1`。
- plan 把后续可恢复 sitemap fetch / refresh / recursive index 调度先收敛成 capacity / row-shape contract：默认 1000 万 site、每站 2 个 root sitemap refs、每个 index 8 个 child sitemap、每个 sitemap 5000 个 URL entry、每日 refresh、64 KiB 平均 sitemap fetch、192 bytes compact refresh row 和 4096 shard，输出 `estimated_root_sitemap_ref_count`、`estimated_child_sitemap_ref_count`、`estimated_total_sitemap_fetch_count`、`estimated_candidate_url_count_per_refresh`、fetch GiB、refresh row GiB 和 per-shard sizing。
- `scheduler_contract` 固定 root source 为 robots `Sitemap:` refs 和 operator seeded refs，index policy 为 bounded same-site recursive sitemap index refresh，URL entry 只在 topic/scope review 后进入 frontier ingest，recrawl signal 为 lastmod 或 content digest change。
- `refresh_row_shape` 只保留 sitemap URL hash、refresh bucket、sitemap depth、sitemap kind、lastmod / ETag / content digest prefix、candidate URL count bucket、warning count bucket 和 parent sitemap hash prefix；limitations 明确 `capacity_plan_only`、`not_sitemap_fetcher`、`not_recursive_sitemap_runtime`、`not_network_request`、`not_frontier_enqueue`、`not_url_seen_store`、`not_topic_scoring_runtime`、`not_host_budget_mutation`、`raw_sitemap_urls_not_returned`、`raw_candidate_urls_not_returned` 和 `payload_bytes_not_read`。

## 建议优先借鉴

1. robots + sitemap 统一作为 scheduler policy 原语。
2. sitemap index lastmod 驱动增量刷新。
3. sitemap URL priority 和 changefreq 只作为站内相对 hint，不能直接覆盖 topic relevance 或 refetch policy。
4. strict scope 默认开启，跨 host sitemap 需要 robots evidence。
5. 继续把 sitemap discovery 从单次解析推进到可恢复的 sitemap fetch / refresh / recursive index 调度。

## 参考资料

- <https://github.com/crawler-commons/crawler-commons>
- <https://crawler-commons.github.io/crawler-commons/0.7/crawlercommons/sitemaps/SiteMapParser.html>
- <https://www.sitemaps.org/protocol.html>
