# IRLbot

## 基本信息

- 类型：large-scale crawler / research crawler
- 主线归属：主线 2
- 论文：IRLbot: Scaling to 6 Billion Pages and Beyond
- 论文页：<https://ir.webis.de/anthology/2008.wwwconf_conference-2008.44/>
- PDF：<https://irl.cs.tamu.edu/people/hsin-tsang/papers/www2008.pdf>

## 为什么纳入

WebArchiver 正在把 frontier 从同步 `run_next()` 选择器推进到可审计、可学习、可扩展的调度控制面。IRLbot 是一个适合主线 2 的 large-scale crawler 参考：它把 URL uniqueness、politeness、high-branching spam、legitimate high-fanout sites 和 infinite loop 风险放在同一套规模问题里讨论。

这对 WebArchiver 的直接启发不是复制 IRLbot 的完整 DRUM / STAR / BEAST 设计，而是在现有 attempt / audit JSON 中先保留紧凑的 fanout pressure evidence：知道某次 capture 发现了多少链接、preview 是否被截断、fanout 属于哪个 bucket，同时不把 raw discovered URL list 写进持久 attempt / audit payload。

## 公开资料里的实现框架细节

- IRLbot 论文报告了单机大规模 crawling 经验，重点关注 URL uniqueness、politeness、spam / trap 和高分支站点带来的规模瓶颈。
- 论文把 rapidly generated URLs、highly-branching spam、legitimate multi-million-page sites 和 server-side script loops 都视为大规模 frontier 会遇到的压力源。
- 它的设计把 domain / site reputation、budget 和 URL queue 管理绑定在一起，避免高分支或低质量来源挤占有限 crawling 资源。
- 论文中的数字规模提醒本项目：raw outlink arrays 不适合作为 attempt / audit 的长期主路径；应保留 compact counts、buckets 和可重放边界。

## 与 WebArchiver 的相同点

- 都需要从已抓取页面提取链接，再把这些链接转化为后续调度证据。
- 都需要识别高分支页面、trap-like branch 和低价值 outlink pressure。
- 都需要让 host/domain budget、frontier update 和 discovery evidence 可以被审计。

## 与 WebArchiver 的关键差异

- IRLbot 是 research-scale crawler；WebArchiver 是 topic-aware、archive/replay-aware、AI-script-aware 的系统。
- IRLbot 重点在 web-scale crawling mechanics；WebArchiver 还要保存 capture evidence、search/readable text、generated script quality 和人工复审。
- WebArchiver 当前没有实现 IRLbot 式 spam reputation、disk-backed durable frontier queue 或 full request-queue budget enforcement。

## 对本项目的启发

- 本轮已在 `FrontierRunner.run_next()` 的成功结果、`frontier_attempts.result_json` 和 `frontier_decision_audits.result_json` 中加入 `discovery_fanout_summary`。
- `discovery_fanout_summary.profile=irlbot-inspired-discovery-fanout-v1`，source 为 `capture_result_discovery_evidence`。
- 摘要字段包括 `discovered_count`、`preview_count`、`preview_truncated`、`fanout_bucket` 和 `raw_url_list_persisted=false`。
- `fanout_bucket` 目前是 count-only bucket：`none`、`low`、`medium`、`high`、`very_high`。
- `raw_url_list_persisted=false` 表示 attempt / audit JSON 不会把脚本返回的 `discovered_urls` 原样落库；长期大规模分析应走 compact link edge aggregate、bounded arc stream 或后续 durable request queue。
- 当前 limitations 明确包含 `count_only`、`not_spam_classifier` 和 `not_durable_request_queue`，避免把 fanout pressure evidence 误当作 IRLbot 式 reputation / budget enforcement。

## 建议优先借鉴

1. 把 high-fanout evidence 作为 frontier pressure 信号，而不是持久化 raw outlink list。
2. 后续将 fanout bucket 与 domain budget、topic branch yield 和 trap suppression 连接。
3. 需要持久请求队列时，优先设计 compact queue / shard / graph inputs，不把 attempt JSON 变成隐式队列。

## 参考资料

- <https://ir.webis.de/anthology/2008.wwwconf_conference-2008.44/>
- <https://irl.cs.tamu.edu/people/hsin-tsang/papers/www2008.pdf>
