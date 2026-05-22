# Google robotstxt

## 基本信息

- 类型：开源 robots.txt parser / Robots Exclusion Protocol implementation
- 主线归属：主线 2
- GitHub：<https://github.com/google/robotstxt>
- RFC 9309：<https://www.rfc-editor.org/rfc/rfc9309.html>

## 为什么纳入

- WebArchiver 的调度层需要把 robots policy 作为可审计输入，而不是在选择 URL 时才临时联网读一次。
- Google robotstxt 是围绕 Robots Exclusion Protocol 的高质量开源实现，适合给 WebArchiver 的 robots policy primitive 定边界。
- Crawler-Commons 已用于 sitemap/robots 共享组件边界；Google robotstxt 补充的是更严格的 robots.txt parsing / allow-disallow 语义。

## 公开资料里的实现框架细节

- 项目目标是解析 robots.txt，并判断 crawler 对某个 URL 是否允许抓取。
- RFC 9309 把 `robots.txt` 定义为 origin 级访问策略，并规范了 user-agent group、`Allow`、`Disallow`、路径匹配和获取位置。
- Google robotstxt 的重点是 parser correctness 和 matcher semantics；它不是 frontier、host budget、sitemap discovery 或 crawl scheduler。
- `Crawl-delay` 和 `Request-rate` 常见于 crawler 生态，但不是 RFC 9309 的核心标准字段；WebArchiver 可以把它们作为可审计 politeness hint，而不是绝对调度命令。

## 与 WebArchiver 的相同点

- 都需要在调度前判断 URL 是否可抓取。
- 都需要把 robots policy 与 host politeness、frontier priority 和 topic relevance 分开。
- 都需要保留 policy evidence，方便解释为什么某个 URL 被允许、推迟或跳过。

## 与 WebArchiver 的关键差异

- Google robotstxt 是 parser/matcher，不负责 URL queue、topic scorer、branch yield、host budget 或 crawl job。
- WebArchiver 需要把 robots 结果落成 scheduler-owned evidence，并和 retry/revisit、domain cooldown、frontier strategy 结合。
- WebArchiver 当前使用 Python 标准库 `urllib.robotparser`，不是直接引入 Google C++ parser。

## 对本项目的启发

- robots evaluation 应支持“已获取 robots.txt body -> policy result”的纯函数路径，避免调度策略只能依赖 `RobotFileParser.read()` 的即时网络副作用。
- `Allow` / `Disallow` 的 allow/deny 结论应与 `crawl_delay`、`request_rate` 等 politeness hint 同时进入结构化结果。
- `Crawl-delay` / `Request-rate` 只应作为 host budget / pacing 的输入证据，不能直接绕过 topic relevance 或 frontier strategy。

## 本轮已落实到 WebArchiver

- 新增 `evaluate_robots_policy(target_url, robots_body, user_agent=...)`。
- 返回 `RobotsPolicyResult`，包含：
  - `allowed`
  - `robots_url`
  - `crawl_delay_seconds`
  - `request_rate`
  - `source = "robots_body"`
- `FrontierStrategyDescriptor` 新增 `robots_policy`，默认记录 `respect_allow_disallow=true`、`respect_crawl_delay=true` 和 `respect_request_rate=true`，并进入 policy snapshot / decision audit。
- `RobotsPolicyResult.to_evidence_json()` 会把 target URL、robots URL、user-agent、allow/deny 结论、crawl-delay、request-rate 和 source 输出成稳定证据 JSON，方便后续落库或写入 audit。
- `FrontierRunner.run_next()` 的 selected attempt / decision result 会记录 `robots_policy_evidence`；当前没有持久 robots.txt body 时状态为 `not_evaluated`，并写明 `robots_body_not_available`，避免把未评估误报成已通过。
- `FrontierRunner.project_frontier()` 现在会读取 `ApexDomain.notes_json["robots_txt_body"]` 作为已持久化 robots body evidence；若 `evaluate_robots_policy()` 判定目标 URL 不允许抓取，投影会写入 `robots-disallowed` suppression hint / reason tag，并把 `robots_policy_evidence.status` 记为 `disallowed`。
- 当持久 robots body 允许抓取且返回 `crawl_delay_seconds` 时，frontier projection 会按同 apex 最近一次 attempt 推导 `next_eligible_at`；尚未到达时投影状态为 `blocked`，reason tag 包含 `robots-crawl-delay`，但不会写入 suppression hint。
- 当持久 robots body 允许抓取且返回 `request_rate` 时，frontier projection 会按同 apex 最近 attempt 的滑动窗口推导 `next_eligible_at`；尚未到达时投影状态为 `blocked`，reason tag 包含 `robots-request-rate`，但不会写入 suppression hint。
- 当持久 robots body 允许抓取时，selected attempt / decision result 的 `robots_policy_evidence` 会记录 `source=apex_domain.notes_json.robots_txt_body`、allow 结论、`crawl_delay_seconds` 和 `request_rate`，不再误报 `robots_body_not_available`。
- 旧 `is_allowed_by_robots()` 仍保留，用于兼容当前调用方。

## 建议优先借鉴

1. 把 robots.txt body 解析做成 scheduler-owned evidence。
2. 后续把 robots politeness pacing 从 projection 级别推进到持久 host budget / lease 层，避免多 worker 并发时只靠投影判断。
3. 后续若标准库解析能力不足，再评估是否引入更严格的 REP parser。

## 参考资料

- <https://github.com/google/robotstxt>
- <https://www.rfc-editor.org/rfc/rfc9309.html>
