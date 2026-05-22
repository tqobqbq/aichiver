# Zstandard 字典压缩

## 基本信息

- 类型：压缩算法 + 字典训练工具
- 主线归属：主线 1
- 官方网站：<https://facebook.github.io/zstd/>
- GitHub：<https://github.com/facebook/zstd>
- 相关提案：Common Crawl WARC 从 gzip 迁移到 zstd 的讨论

## 公开资料里的实现框架细节

- zstd 是 Facebook 开发的通用压缩算法，在速度和压缩率上均优于 gzip。
- 字典压缩模式：用代表性语料训练共享字典，压缩小文件时效果显著提升。
- 训练工具：`zstd --train` 从样本文件集合生成字典文件。
- 官方 dictionary builder 建议训练集包含大量样本（理想情况下超过 100 个），训练集总大小通常约为目标字典大小的 100 倍；样本较大时训练只使用每个样本开头的一段内容。
- 实测数据：zstd + 字典比 gzip 压缩率提升约 37%，速度相当或更快。
- Python 绑定：`zstandard` 库支持字典压缩，API 与标准 zstd 一致。
- Common Crawl 社区已有将 WARC 文件从 gzip 切换到 zstd 的公开提案。
- 字典可以按域名或内容类型分组训练，针对不同语料优化压缩率。
- 官方文档强调不存在通用字典；字典越贴近数据类型，收益越好，因此 WebArchiver 应按 content type、host/site hash、topic/crawl profile 和时间窗口分段，而不是全局共享一个 dictionary。

## 与 WebArchiver 的相同点

- 都需要大规模存储 WARC 文件，压缩率直接影响存储成本。
- 都需要在写入时压缩，在读取时解压，对速度有要求。
- 都面向 10^11 量级的 capture 存储需求。

## 与 WebArchiver 的关键差异

- zstd 字典压缩是存储层优化，不涉及 frontier 调度、AI 脚本和 learning loop。
- 字典需要定期重训练以适应语料变化，增加了运维复杂度。
- 字典文件需要与 WARC 文件一起管理，读取时需要加载对应字典。
- dictionary id / digest 必须和压缩 payload metadata 一起保存，否则读取时无法可靠选择正确 dictionary。

## 对本项目的启发

- WebArchiver 的 WARC 写入层可以引入 zstd 字典压缩，替换当前的 gzip。
- 按域名或 content-type 分组训练字典，可以进一步提升压缩率。
- 在 10^11 captures 规模下，37% 的压缩率提升意味着显著的存储成本节省。
- `warcio` 已支持 zstd，迁移成本较低。
- 先不要直接替换 WARC writer 或 pending body runtime；应先暴露 dictionary training / artifact registry / mapping index 的只读容量计划，估算样本读取量、dictionary artifact 体积、mapping row 成本和净节省。

## 已落地到本项目

- 新增 `capture_zstd_dictionary_training_plan()`，返回 `zstd-dictionary-training-capacity-plan-v1`。
- 新增 `GET /api/captures/zstd-dictionary-training-plan`，参数包括 `expected_compressed_object_count`、`average_compressed_body_bytes`、`dictionary_segment_count`、`samples_per_dictionary`、`average_sample_bytes`、`target_dictionary_bytes`、`dictionary_rotation_days`、`mapping_row_bytes`、`expected_dictionary_compression_savings_rate` 和 `shard_count`。
- profile 用 `zstd_external_body_object_plus_segment_dictionary_registry` 模型估算 baseline compressed body bytes、dictionary-compressed body bytes、dictionary artifact bytes、mapping index bytes、net storage saved bytes 和 per-shard mapping pressure。
- `dictionary_training.segment_key_fields` 只使用 content-type bucket、site/host hash prefix、topic/crawl profile 和 capture month；`dictionary_artifacts.artifact_key_shape=zstd-dictionaries/{segment_id}/{rotation_epoch}/{dictionary_digest}.dict`。
- limitations 明确 `capacity_plan_only`、`not_dictionary_trainer`、`not_runtime_compressor`、`not_warc_writer`、`not_wacz_builder`、`not_payload_recompression_job`、`raw_urls_not_returned`、`payload_bytes_not_read` 和 `artifact_paths_not_returned`，避免把 capacity plan 误认为真实 trainer 或 compressor。

## 建议优先借鉴

1. 用 `zstandard` 库替换 WARC 写入中的 gzip，先不用字典验证基础压缩率提升。
2. 从生产语料中采样训练域名级字典，测量实际压缩率增益。
3. 把字典文件版本化存储，与 WARC 文件关联，确保读取时可以加载正确字典。

## 参考资料

- <https://facebook.github.io/zstd/>
- <https://github.com/facebook/zstd>
- Common Crawl zstd 提案：<https://groups.google.com/g/common-crawl/c/zstd>
