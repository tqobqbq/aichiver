# Colly

## 基本信息

- 类型：开源 Go web scraping 框架
- 主线归属：主线 2 和主线 3
- GitHub：<https://github.com/gocolly/colly>
- 官方文档：<https://go-colly.org/docs/>
- GitHub stars：25,298（截至 2026-05-16）
- 最近活跃：`2026-04-24T09:58:24Z`

## 公开资料里的实现框架细节

- 核心抽象是轻量 collector。
- 站点逻辑通常围绕 callback 组织：
  - `OnRequest`
  - `OnResponse`
  - `OnHTML`
  - `OnXML`
  - `OnError`
- `LimitRule` 把限速、并发和延迟表达成独立规则。
- request context 可携带跨回调 metadata。
- storage 可以插拔，用于去重、cookie 和其他运行状态。
- 它强调开发者体验：少量代码即可声明抓取、解析、跟链和保存逻辑。

## 与 WebArchiver 的相同点

- 都需要给站点特化逻辑一个简洁的脚本/回调模型。
- 都需要把请求上下文、解析回调和链接发现串起来。
- 都需要限速、并发、去重和错误处理。

## 与 WebArchiver 的关键差异

- Colly 是 scraping 框架，不是归档系统。
- Colly 没有 WebArchiver 的 replay、artifact manifest、AI trial、route package 和结构化 DDL 治理。
- Colly 的 per-site collector 可以直接控制 traversal；WebArchiver 应让全局 frontier 和 politeness 继续归平台所有。

## 对本项目的启发

- AI 生成脚本不一定要长期生成任意 Python；可以逐步演进成受控 callback / collector spec。
- `LimitRule` 的表达方式适合映射到 `HostBudgetState` 和 frontier policy，而不是散落在脚本里。
- request context 应携带 scorer version、source URL、branch signature、topic evidence 和保存决策，方便后续学习闭环复盘。
- route package runtime 可以提供类似 collector 的 helper API，让脚本专注 extraction 和 link discovery。
- 轻量 API 很重要，但不能牺牲平台对 queue、politeness、persistence 和 schema 的控制。

## 建议优先借鉴

1. 为 generated spec / route package 设计更窄的 collector-style runtime。
2. 把限速规则统一收敛到 host budget policy。
3. 把 request context 做成跨回调的一等对象。
4. 把脚本可做的事情限制在发现、提取、保存声明和 evidence emission。

## 参考资料

- <https://github.com/gocolly/colly>
- <https://go-colly.org/docs/>
- <https://go-colly.org/docs/examples/rate_limit/>
