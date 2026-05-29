# Heritrix 3

## 基本信息

- 类型：开源、互联网档案馆系的 web-scale archival crawler
- 主线归属：主线 1 和主线 2
- GitHub：<https://github.com/internetarchive/heritrix3>
- 官方文档：<https://heritrix.readthedocs.io/>
- GitHub stars：3,225（截至 2026-05-14）
- 最近活跃：`2026-05-12T07:44:36Z`

## 公开资料里的实现框架细节

- 明确以“crawl job”作为操作单元，而不是只暴露一个爬虫函数。
- 采用 bean-based job configuration。
- 文档直接给出了典型 frontier bean：
  - `org.archive.crawler.frontier.BdbFrontier`
- 典型 crawl job 由多段 processor / chain 组成：
  - seed / scope
  - frontier
  - fetch
  - postprocess / disposition
- frontier 是 operator 可观察的 job 组件；本项目已借鉴为 `frontier_queue_summary.profile=heritrix-inspired-frontier-queue-summary-v1`，按 apex host 汇总 runtime frontier projection 的 total / eligible / blocked / suppressed / terminal / unknown、`next_eligible_at` 和 `max_priority`，便于先查看 host queue 层面的调度压力与释放时间。
- Heritrix 的 scope / frontier 思路还提醒 operator 需要看到单个 URL 为什么被接受、等待或拒绝；本项目已在每个 serialized decision item 上增加 `decision_rule_evidence.profile=heritrix-inspired-frontier-decision-rule-evidence-v1`，列出 status、domain eligibility、suppression 和 time 四类规则证据。
- Heritrix job configuration 里的 decide rules 使用 ACCEPT / REJECT / PASS 语义来组合 scope 判断，sheets 可以按 SURT / domain / path 覆盖站点级配置；这启发本项目把 frontier projection 的 scope 边界单独输出为 compact profile，而不是只从 selected URL 反推。
- 对 operator responsibility 非常强调：
  - robots
  - politeness policy
  - contact info in User-Agent
- 有成熟的 Web UI 和 REST API 来管理 job。
- 新版本公开支持 `BrowserProcessor`，说明它已经把浏览器采集纳入可配置 processor，而不是外挂脚本。

## 与 WebArchiver 的相同点

- 都不是一次性脚本，而是希望做成“可运营、可治理”的抓取系统。
- 都需要显式的 frontier、scope、policy、operator control。
- 都关心归档质量和站点负载责任。

## 与 WebArchiver 的关键差异

- Heritrix 的思维中心是“标准化 crawl job + processor chain”，WebArchiver 的差异化在于：
  - Python-first
  - per-site script / route package
  - AI specialization
- Heritrix 并不面向“生成站点专用脚本”。
- Heritrix 的 replay/render 也不是 `render_view(capture_id)` 这种 capture-centric 产品边界。

## 对本项目的启发

- WebArchiver 应把“crawl job policy”独立出来，不要把全局调度策略揉进脚本层。
- 现在的 frontier 逻辑还偏应用内投影，后续应该更像 job-owned policy object：
  - scope
  - budget
  - politeness
  - recrawl
  - browser escalation rules
- 在还没有完整持久 frontier queue 前，先把 runtime projection 暴露为有界 queue report：`GET /api/frontier/next-decision` 和 `frontier_attempts.result_json.frontier_decision_audit.decision_json.frontier_queue_summary` 已返回 Heritrix-inspired per-host queue summary；serialized decision item / candidate snapshot item 也带 `decision_rule_evidence`，解释该 URL 的 `final_decision` 是 `scheduler_selectable`、`blocked`、`suppressed`、`terminal` 还是 `unknown`。这些都不是恢复日志或 BDB frontier，只是 operator-facing 诊断证据。
- 新增 `GET /api/frontier/scope-profile` 和 `heritrix-inspired-frontier-scope-profile-v1`，从 bounded runtime projection 聚合 `scope_decision_counts`、`scope_rule_profiles`、`suppression_hint_profiles` 和 `reason_tag_profiles`。它只返回低基数规则名和计数，不返回 raw URLs，也不是 Heritrix BDB frontier、scope enforcement runtime 或 site-specific sheet engine。
- 新增 `GET /api/frontier/crawl-trap-pressure-profile` 和 `bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1`，把 crawl trap evidence 作为 scope review 的低基数 pressure profile 输出；它把 trap evidence 与 topic negative label 分开，不返回 raw URLs，也不自动更新 suppression policy。
- `BrowserProcessor` 这类设计值得借鉴：
  - 浏览器采集是一种受控 capability
  - 不应等价于“任意代码都能做任何事”

## 建议优先借鉴

1. crawl job 配置对象与 operator surface。
2. frontier / processor / fetch / postprocess 的清晰边界。
3. browser capability 的受控接入，而不是脚本完全自由发挥。

## 参考资料

- <https://github.com/internetarchive/heritrix3>
- <https://heritrix.readthedocs.io/en/latest/configuring-jobs.html>
- <https://heritrix.readthedocs.io/en/latest/bean-reference.html>
- <https://heritrix.readthedocs.io/en/latest/api.html>
