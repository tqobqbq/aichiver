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
- Middleware 机制也值得借：
  - request scheduling middleware
  - response processing middleware
  - render escalation middleware
  - topic scoring middleware

## 建议优先借鉴

1. 明确 engine/scheduler/capture/extract/storage 边界。
2. 引入 slot-aware、自适应的节流策略。
3. 补一层 middleware / hook 体系，避免把跨站逻辑塞进脚本。

## 参考资料

- <https://github.com/scrapy/scrapy>
- <https://docs.scrapy.org/en/latest/topics/architecture.html>
- <https://docs.scrapy.org/en/master/topics/autothrottle.html>
- <https://docs.scrapy.org/en/master/topics/jobs.html>
- <https://docs.scrapy.org/en/master/topics/downloader-middleware.html>

