# warcio

## 基本信息

- 类型：Python WARC / ARC streaming IO library
- 主线归属：主线 1
- GitHub：<https://github.com/webrecorder/warcio>
- 文档：<https://warcio.readthedocs.io/>
- PyPI：<https://pypi.org/project/warcio/>
- 当前状态：PyPI 显示 `Production/Stable`，支持 Python 3.8-3.13（截至 2026-05-17 查询）

## 公开资料里的实现框架细节

- warcio 是 Webrecorder 项目的一部分，也是从 pywb 的 WARC 读写组件拆分出来的独立库。
- 核心定位是低层、流式 WARC / ARC record IO，而不是完整 crawler、replay server 或搜索系统。
- 支持读取和写入 WARC 1.0 / 1.1 标准记录。
- 读侧以 `ArchiveIterator` 这类 stream iterator 为核心，而不是要求一次性把整个 WARC 文件加载进内存。
- 写侧支持 WARC response / request / warcinfo / revisit / custom record 等归档记录类型。
- 公开资料还提到它可以直接 capture Python HTTP/S traffic 到 WARC 文件，但这类 monkey patch 捕获更适合受控工具，不适合作为 WebArchiver 的默认执行边界。

## 与 WebArchiver 的相同点

- 都需要把 HTTP request / response 变成可长期保存、可回放、可重新解释的归档证据。
- 都需要把 WARC record 看作证据流，而不是应用内一次性 JSON 摘要。
- 都需要对 WARC record headers、payload digest、record type 和 replay/export 兼容性保持清晰边界。

## 与 WebArchiver 的关键差异

- warcio 是 WARC IO library，不提供 capture governance、frontier scheduling、AI generated spec、trial worker 或 search index。
- warcio 只关心 WARC / ARC record stream；WebArchiver 当前内部证据以 `capture_id`、artifact、manifest、dependency index 和 topic relevance metadata 组织。
- WebArchiver 需要在内部证据模型和外部 WARC/WACZ package 之间做显式映射，而不是把 WARC 文件当成唯一事实源。

## 对本项目的启发

- `portable_formats.warc` 不应长期停留在 descriptor；后续应有真实 WARC writer 边界，把 GET/POST capture、headers、payload、topic relevance extension headers 和 dependency index 输入映射到 WARC records。
- WARC writer 应该是 export 层能力，而不是 capture runtime 的唯一保存方式。内部仍保留 artifact lineage，导出时生成标准 record stream。
- WARC 生成应支持 stream 写出，避免大包导出时把所有 artifact 一次性读入内存。
- 实际 WARC stream 应以前置 `warcinfo` record 说明 writer profile、source capture 和后续 record count，并让后续 request / response record 通过 `WARC-Warcinfo-ID` 指回该 record，让导出文件离开 WebArchiver manifest 后仍保留基本来源证据。
- 实际 WARC record 的 `WARC-Payload-Digest` 会按导出时读取到的 payload bytes 重新计算 sha256，而不是盲信 manifest 中的 artifact hash；artifact hash 仍保留为内部 lineage evidence。
- request / response / warcinfo / revisit / custom metadata record 的分工，可以帮助 WebArchiver 把原始响应、主题相关性、依赖 QA、保存策略和派生文本分层落到标准 record 上。
- 当前 response WARC record 已把 `replay_qa.qa_version` / `replay_qa.status` / `replay_qa.failures` 映射为 `WebArchiver-Replay-QA-Version` / `WebArchiver-Replay-QA-Status` / `WebArchiver-Replay-QA-Failures` extension headers，让导出的 WARC 离开 WebArchiver manifest 后仍能保留轻量 replay readiness 证据。
- 当前 response WARC record 还会复用 `decide_replay_rewrite()`，把 HTML/CSS response 以及缺失 content type 但 HTML-like decoded text 的 `dependency_qa.status`、checked、archived 和 missing 计数映射为 `WebArchiver-Dependency-QA-Status`、`WebArchiver-Dependency-QA-Checked`、`WebArchiver-Dependency-QA-Archived` 和 `WebArchiver-Dependency-QA-Missing` extension headers；header 只保留摘要，缺失依赖明细仍留在 WebArchiver export package / dependency-index endpoint 中。
- `portable_formats.warc.writer.extension_headers` 会列出实际 WARC stream 可能写出的 WebArchiver extension headers，避免 readiness descriptor 和导出 record header 脱节。
- 如果以后引入实际 WARC 文件，测试应至少验证 record type、target URI、content type、payload digest、extension headers 和可迭代读取。

## 建议优先借鉴

1. 用 stream-oriented writer 生成 WARC，而不是一次性拼接字符串。
2. 明确 response record 与 metadata/custom record 的边界。
3. 把 topic relevance、save policy、dependency QA 作为可审计 WARC extension metadata，而不是只放在 WebArchiver manifest。
4. 在 export package 中增加 WARC generation evidence：writer profile、record count、digest strategy、source capture ids 和 read failures。

## 参考资料

- <https://github.com/webrecorder/warcio>
- <https://warcio.readthedocs.io/>
- <https://warcio.readthedocs.io/en/latest/api.html>
- <https://pypi.org/project/warcio/>
