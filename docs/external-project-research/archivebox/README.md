# ArchiveBox

## 基本信息

- 类型：开源自托管网页归档系统
- 主线归属：主线 1，兼顾少量主线 2
- GitHub：<https://github.com/ArchiveBox/ArchiveBox>
- 官方文档：<https://docs.archivebox.io/>
- GitHub stars：27,464（截至 2026-05-14）
- 最近活跃：`2026-05-13T15:37:40Z`

## 公开资料里的实现框架细节

- 核心定位不是“通用爬虫框架”，而是“把 URL 保存成长期可读的归档集合”。
- 一个 URL 会并行产出多种冗余快照和派生物，公开文档明确列出：
  - original HTML/CSS/JS
  - single-file HTML
  - screenshot PNG
  - PDF
  - TXT / article text
  - JSON metadata
  - WARC
  - 媒体下载、git clone 等特化输出
- 存储策略偏“朴素但耐久”：
  - ordinary files & folders
  - SQLite
  - 尽量不依赖专有格式
- 访问面很多：
  - CLI
  - Web UI
  - Python API
  - filesystem 直接读取
- 输入面也很多：
  - 单 URL
  - bookmarks/history
  - RSS / feeds
  - browser extension
  - 定时导入

## 与 WebArchiver 的相同点

- 都把“抓下来并长期保留”看得比单次提取更重要。
- 都不满足于只存一份正文文本，而是保留多种证据形态。
- 都接受浏览器扩展/外部导入作为采集入口。

## 与 WebArchiver 的关键差异

- ArchiveBox 的中心对象是“snapshot collection”，WebArchiver 的中心对象是：
  - artifact 证据
  - `render_view(capture_id)`
  - script / route package 治理
- ArchiveBox 基本不解决“搜索引擎式 frontier 调度”和“主题命中学习”。
- ArchiveBox 也没有 WebArchiver 这种 AI 生成脚本、trial、benchmark、人工晋升链路。

## 对本项目的启发

- 不要过早把“原始证据”和“派生提取结果”混成一种对象。
  - 原始证据应该长期可重放、可导出。
  - 派生正文、结构化字段、摘要应当是附着层。
- 可以把当前 capture artifact 再扩成“多产物归档矩阵”：
  - 原始响应
  - 单文件 HTML
  - screenshot
  - PDF
  - readability/article text
  - WARC/WACZ 打包
- 应该补更强的“脱离平台也可用”的导出能力。ArchiveBox 在这点上非常强。

## 建议优先借鉴

1. 多种 capture output 并存，而不是强行选一个 canonical render artifact。
2. 更清晰的 archive layout / export package 约定。
3. 把“证据层”和“正文提取层”分开建模。

## 参考资料

- <https://github.com/ArchiveBox/ArchiveBox>
- <https://docs.archivebox.io/>
- <https://archivebox.io/>

