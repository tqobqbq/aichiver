# BUbiNG

## 基本信息

- 类型：web-scale distributed crawler
- 主线归属：主线 2
- 项目页：<https://law.di.unimi.it/software/bubing/>
- GitHub：<https://github.com/LAW-Unimi/BUbiNG>

## 为什么纳入

WebArchiver 的 frontier 已经有 host budget、robots、sitemap、leases、attempts、strategy scorecard 和 bounded replay。BUbiNG 提供的是更偏 web-scale frontier engineering 的参照：per-host politeness、URL normalization、distributed fetching、DNS/fetch 分离和 crawl trap resistance。

它提醒本项目：搜索引擎式自动迭代爬取的难点不是“下一条 URL 排序”，而是 host-level fairness、trap suppression、恢复、去重和可扩展队列。

## 公开资料里的实现框架细节

- BUbiNG 面向大规模分布式 crawling，强调 high-performance 和 politeness。
- web-scale frontier 通常需要按 host / scheme / normalized URL 管理队列。
- crawl trap、重复 URL、无限日历 / 搜索结果页等路径需要在 frontier 层被持续压制。
- DNS、fetch、parse、frontier update 等阶段需要明确边界，便于扩容和恢复。

## 与 WebArchiver 的相同点

- 都需要 per-host politeness 和 concurrency control。
- 都需要 URL canonicalization / duplicate suppression。
- 都需要识别低价值或陷阱链接，防止 frontier 被模板和 trap 污染。

## 与 WebArchiver 的关键差异

- BUbiNG 是通用大规模 crawler；WebArchiver 是 topic-aware、AI-script-aware、evidence-governed crawler。
- WebArchiver 不追求盲目 web-scale；它更重视主题命中、保存价值和可审查学习。
- WebArchiver 当前 frontier 仍是应用内服务，不是分布式 crawler cluster。

## 对本项目的启发

- host budget 应继续从简单 concurrency 走向 rolling latency / yield / failure 自适应 pacing。
- duplicate suppression 不应只看 exact URL；canonical key、query trap、calendar trap 和 low-yield branch 都应进入 evidence。
- `candidate_snapshot_replay` 目前是 bounded replay，不是完整 candidate-set counterfactual replay；后续要持久更多候选池证据。
- bounded replay 证据本身也要有体积上限和策略版本；本轮已把 `candidate_snapshot_limit` 纳入 `FrontierStrategyDescriptor.audit_policy`，让 replay evidence 不会在十亿级 URL 和千亿次抓取下膨胀成隐式全量队列。
- runtime projection 的 bounded candidate batch 不能被已知 suppressed / terminal / waiting rows 消耗；本轮已把 execution-filtered projection 和 diagnostic projection 分开，`include_suppressed=false` 的 `_candidate_rows()` 会在数据库侧先过滤持久 `suppression_reason`、非 `queued` / `retry` / `revisit` 状态、未释放 retry/revisit、future `ApexDomain.cooldown_until` 和 banned / paused domain，再取 bounded batch；`_candidate_rows_paginated()` 保持同一 execution prefilter contract，`include_suppressed=true` 仍保留这些 rows 供 operator summary / queue evidence 审计。
- URL normalization 的持久身份也需要紧凑化；本轮已让 runtime projection 保留可读 `canonical_key`，同时把其 SHA-256 hex digest 写入 `TopicFrontierState.duplicate_cluster_key` 并建立 `ix_topic_frontier_states_duplicate_cluster`，用于后续 duplicate cluster lookup，避免把完整 canonical URL 当作大规模去重索引主路径。后续又把 canonical frontier identity 抽到 `scheduler.url_identity`，让 sitemap frontier ingest 在创建或更新 state 时直接写入 compact duplicate key，projection 继续 backfill 旧数据。
- low-yield path branch evidence 已影响 frontier ranking：同一 host 下低产出的 path signature 会降低候选优先级，但不会直接转成 host cooldown，避免把局部路径陷阱误判成整站不可抓。
- crawl trap suppression 应和 topic relevance 学习分开记录，避免把“主题不相关”和“爬虫陷阱”混成同一个负样本。
- 本轮已新增 `GET /api/frontier/crawl-trap-pressure-profile` 和 `bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1`，从 bounded runtime projection 聚合 query/search/calendar 等 trap evidence 的 pressure；它只返回低基数 `trap_signal_profiles`、reason / suppression / path-class counts，不返回 raw URLs，也不训练 trap classifier 或自动改 suppression。

## 建议优先借鉴

1. per-host politeness queues。
2. URL normalization and duplicate suppression。
3. crawl trap evidence and suppression reasons。
4. stage separation for fetch / parse / frontier update。

## 参考资料

- <https://law.di.unimi.it/software/bubing/>
- <https://github.com/LAW-Unimi/BUbiNG>
