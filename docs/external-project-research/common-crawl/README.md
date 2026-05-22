# Common Crawl

## 基本信息

- 类型：公开 Web crawl corpus / WARC dataset / URL index
- 主线归属：主线 1，兼顾主线 2 的大规模索引边界
- 官网：<https://commoncrawl.org/>
- 数据文档：<https://commoncrawl.org/get-started>
- GitHub：<https://github.com/commoncrawl>
- 最近状态：仍持续发布公开 crawl 数据集（截至 2026-05-17，通过官网与公开资料查询）

## 公开资料里的实现框架细节

- Common Crawl 的核心产物不是在线 crawler API，而是公开、可下载、可批处理的 Web crawl corpus。
- 数据分层非常清楚：
  - WARC：原始 HTTP request / response 级归档记录。
  - WAT：从 WARC 派生出的元数据、HTTP header、链接、HTML metadata 等结构化摘要。
  - WET：从 HTML 页面抽取出的纯文本内容。
  - URL / CDX index：按 URL、时间和文件 offset 定位具体 WARC record。
- 这种模型把“原始证据”和“派生解释层”严格分开，便于后续重新抽取、重新索引或用不同模型解释。
- WARC/WAT/WET 不是替代关系：WARC 负责可追溯原始证据，WAT/WET 负责规模化分析和搜索索引输入。
- URL index / record offset 思路说明，大规模 replay 或搜索不应依赖全量扫描 artifact，而应有可定位的索引层。

## 与 WebArchiver 的相同点

- 都需要保留可追溯的网页证据，而不是只保存一次抽取结果。
- 都需要从原始保存结果派生搜索索引、文本、链接和元数据。
- 都需要让保存结果未来可被重新解释。

## 与 WebArchiver 的关键差异

- Common Crawl 是公开批量数据集；WebArchiver 是有主题、有脚本治理、有 operator API 的自建采集平台。
- Common Crawl 不解决 AI 生成站点脚本、结构化 DDL、trial acceptance 或 route package 晋升。
- Common Crawl 更强调 corpus interchange；WebArchiver 还要处理 capture manifest、render view、frontier feedback 和保存决策。

## 对本项目的启发

- WebArchiver 的 export package 不应只描述 WARC/WACZ；还应为 WAT/WET 这类派生格式留 readiness descriptor，明确哪些派生物已生成、哪些只是可由 manifest / artifact / dependency index 生成。
- `capture_id` 内部证据模型和外部 corpus/export 模型要分层：内部用 artifact lineage，外部导出时映射成 WARC/WAT/WET/WACZ 等格式。
- search indexing 更接近 WET/WAT 的消费方，不应该替代原始 WARC/capture 证据。
- dependency index、topic relevance metadata、link observations 都可以看作 WebArchiver 自己的 WAT-like 派生解释层。

## 建议优先借鉴

1. 在 `portable_formats` 中显式列出 WAT/WET readiness descriptor，即使当前还不生成实际文件。
2. 把 WET-like readable text、WAT-like metadata / links 与 WARC evidence 分开描述。
3. 当前单 capture `.wacz` 的 `indexes/index.cdxj` 已在 WARC bytes 生成后写入 response WARC record `offset` 和 record byte `length`；后续再把 record locator / artifact key 索引扩展到多 capture package 或独立 export index，避免 replay/search 依赖全量扫描。
4. 保持派生格式可重建：WAT/WET/search document 都应能从 artifact + manifest 重新生成。

## 参考资料

- <https://commoncrawl.org/>
- <https://commoncrawl.org/get-started>
- <https://github.com/commoncrawl>
