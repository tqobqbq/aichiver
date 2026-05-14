# Browsertrix Crawler

## 基本信息

- 类型：开源高保真浏览器归档爬虫
- 主线归属：主线 1，同时强关联主线 2
- GitHub：<https://github.com/webrecorder/browsertrix-crawler>
- 官方文档：<https://crawler.docs.browsertrix.com/>
- GitHub stars：1,036（截至 2026-05-14）
- 最近活跃：`2026-05-13T22:56:17Z`

## 公开资料里的实现框架细节

- 核心运行形态是“browser-native crawl”：
  - 使用 Puppeteer 控制 Brave
  - 通过 CDP 捕获浏览器侧数据
- 输出目标直接对齐归档生态：
  - WARC
  - WACZ
  - crawl outputs / profile outputs
- 不是把浏览器当 fallback，而是把浏览器当主采集器。
- 支持并行浏览器 worker。
- 支持 browser profile 创建和复用，适合登录态、Cookie、个性化站点。
- 有专门的 QA crawling：
  - 对比 crawl 时浏览器看到的内容
  - 与 replay/WACZ 中可回放结果做比较
- dedupe 架构公开得比较具体：
  - 以 URL hash / payload digest 做 dedupe
  - 用 Redis 记录 dedupe data
  - 可写 WARC revisit 记录
  - 可跟踪不同 WACZ 之间的依赖关系

## 与 WebArchiver 的相同点

- 都重视浏览器时代网页的高保真采集。
- 都已经把 replay/export 视为核心问题之一，而不是“顺手做一下”。
- 都需要处理“同一站点多页面、多轮爬取”的证据组织问题。

## 与 WebArchiver 的关键差异

- Browsertrix 主要解决“高保真归档 crawl”，WebArchiver 还要同时解决：
  - topic frontier
  - AI 站点特化
  - generated script governance
- Browsertrix 偏通用 crawl policy + browser orchestration，不走 per-site Python script 路线。
- WebArchiver 当前已经有 `render_view(capture_id)`、route package、generated trial boundary，这些是 Browsertrix 没有的产品形态。

## 对本项目的启发

- 浏览器捕获不应该只是 `Playwright baseline`，而应升级为一条一等公民的 capture pipeline。
- 当前的 WARC readiness descriptor 还不够，后续应考虑真正的 WACZ package。
- dedupe 不该只停留在 artifact hash 复用，应进一步进入：
  - revisit record
  - crawl-to-crawl dependency
  - replay package dependency graph
- replay QA 值得单独建层，放在原始 artifact 和最终 render 之间。
- browser profile 应该成为正式对象，而不是零散的运行时参数。

## 建议优先借鉴

1. browser profile 生命周期。
2. WARC/WACZ 真正落地。
3. dedupe + revisit + dependency tracking。
4. replay QA 的独立产物层。

## 参考资料

- <https://github.com/webrecorder/browsertrix-crawler>
- <https://crawler.docs.browsertrix.com/>
- <https://crawler.docs.browsertrix.com/user-guide/browser-profiles/>
- <https://crawler.docs.browsertrix.com/user-guide/qa/>
- <https://crawler.docs.browsertrix.com/develop/dedupe/>

