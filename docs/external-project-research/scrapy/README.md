# Scrapy

## 基本信息

- 类型：开源 Python 爬虫框架
- 主线归属：主线 2
- GitHub：<https://github.com/scrapy/scrapy>
- 官方文档：<https://docs.scrapy.org/>
- GitHub stars：61,649（截至 2026-05-14）
- 最近活跃：`2026-05-12T20:03:14Z`

## 公开资料里的实现框架细节

- 官方架构图非常清楚，核心组件固定：
  - Engine
  - Scheduler
  - Downloader
  - Spiders
  - Item Pipeline
  - Downloader Middleware
  - Spider Middleware
- Scheduler 负责 request queue 和 duplicate filtering。
- Scheduler-owned priority queue 是 Scrapy 边界感里最值得保留的一点：spider 可以产生 request，但全局顺序、优先级和去重应由 scheduler 层统一决定。
- Downloader 负责抓取执行，middleware 可在请求和响应两侧插入策略。
- Spider 只负责“如何从响应中提取 item 和新 request”，不负责底层 transport。
- Item Pipeline 负责结果清洗、验证、持久化。
- 有 `JOBDIR` 支持长任务 pause/resume。
- 有 AutoThrottle：
  - 根据延迟动态调节并发和下载速度
  - 按 download slot 做 pacing，而不是全局一个冷却值

## 与 WebArchiver 的相同点

- 都是 Python-first。
- 都需要将“发现链接”和“处理页面”分开。
- 都需要在平台层放共享抓取策略，而不能把一切都丢给站点脚本。

## 与 WebArchiver 的关键差异

- Scrapy 更适合传统 scraping pipeline，不是归档系统。
- Scrapy 没有 WebArchiver 的 artifact/replay/render 目标。
- Scrapy 也没有 AI 生成脚本、trial worker、route package governance。

## 对本项目的启发

- 你这个项目的 `application/frontier.py`、`scheduler/`、`capture/`、`extract/` 已经有 Scrapy 式分层雏形，但还不够硬。
- 最值得借的是“边界感”：
  - Scheduler 决定谁该抓
  - Downloader/Capture 决定怎么抓
  - Script/Spider 决定从页面发现什么、提取什么
  - Pipeline/Storage 决定怎么持久化和索引
- `AutoThrottle` 的思路很适合替代当前较粗的 domain cooldown。
- Scrapy AutoThrottle 的官方边界是按 download slot 用 latency / target concurrency 调整 download delay；WebArchiver 不能直接照搬为全局 cooldown，而应先把 host slot 的等待原因、并发饱和、rolling latency、target latency 和 adaptive delay 做成 compact profile。
- Middleware 机制也值得借：
  - request scheduling middleware
  - response processing middleware
  - render escalation middleware
  - topic scoring middleware
- Scrapy 的 duplicate filtering / request fingerprint 思路提醒 WebArchiver：canonical duplicate 不应只是运行时丢弃，还应留下稳定 fingerprint 和“重复了谁”的诊断证据，方便 operator 判断链接发现质量。

## 本轮已落实到 WebArchiver

- `FrontierRunner.project_frontier(..., include_suppressed=True)` 对 canonical duplicate 项现在会保留 `canonical_key` 和 `duplicate_of_frontier_id`，并继续以 `duplicate-canonical-url` 作为 suppression hint / reason tag。
- `next_decision()` 的 selected decision item 会序列化 `canonical_key`，让当前调度选择可以和 Scrapy-style request fingerprint / dupefilter 思路对齐。
- 当前这仍是运行时 frontier projection 级别的去重证据，不是持久 RequestQueue / scheduler-owned dupefilter 表。
- `GET /api/frontier/host-pacing-profile` 现在返回 `scrapy-autothrottle-inspired-host-pacing-profile-v1`，从 bounded runtime frontier projection 和 `host_budget_states` 汇总 scheduler selectable / waiting / suppressed counts、`domain_cooldown` / `frontier_next_eligible` / `robots_crawl_delay` 等 wait reason counts、host budget status counts、saturated host count、cooldown host count、rolling latency / target latency / adaptive delay 覆盖度。limitations 明确包含 `not_runtime_autothrottle_controller`、`bounded_projection_only` 和 `raw_urls_not_returned`。
- `GET /api/frontier/ready-queue/claim-preview` 与 `POST /api/frontier/ready-queue/claim-next` 现在返回 `claim_order_policy`，把 shard-local `single_shard_hot_key_order` 和无 shard filter 的 `global_ready_bucket_topic_order` 分开；这让 scheduler-owned priority queue 在全局 caller 下先按 ready bucket、topic score 和 branch yield 排序，而不是把低编号 shard 永远排在前面。

## 建议优先借鉴

1. 明确 engine/scheduler/capture/extract/storage 边界。
2. 引入 slot-aware、自适应的节流策略。
3. 补一层 middleware / hook 体系，避免把跨站逻辑塞进脚本。

## 参考资料

- <https://github.com/scrapy/scrapy>
- <https://docs.scrapy.org/en/latest/topics/architecture.html>
- <https://docs.scrapy.org/en/latest/topics/autothrottle.html>
- <https://docs.scrapy.org/en/master/topics/autothrottle.html>
- <https://docs.scrapy.org/en/master/topics/jobs.html>
- <https://docs.scrapy.org/en/master/topics/downloader-middleware.html>
