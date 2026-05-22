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

## 建议优先借鉴

1. stage 化和事件流化。
2. 每一阶段独立指标和审计。
3. 把同步 “run-next” 逐步演进成可恢复 worker 流程。

## 参考资料

- <https://github.com/apache/stormcrawler>
- <https://stormcrawler.apache.org/docs/>
- <https://stormcrawler.apache.org/docs/quickstart/>
