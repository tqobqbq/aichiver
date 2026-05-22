# Apache Beam

调研日期：2026-05-21

官方资料：

- https://beam.apache.org/documentation/programming-guide/

## 与 WebArchiver 的关系

Apache Beam 把大规模数据处理抽象成 `Pipeline`、`PCollection` 和 `PTransform`：pipeline 从输入读数据，经过一系列 transform，最后写输出；这些抽象同时适用于 batch 和 streaming。

WebArchiver 的长期形态会同时有 batch 与 streaming：

- frontier ready queue / attempt log 是 streaming-like state update。
- replay / WARC / WACZ / WET / WAT 导出是 batch-like derived corpus。
- AI generated crawler 的 profile/generate/evaluate/register 是小型 pipeline。
- topic learning 把 review labels、attempt outcomes、branch yield、search/replay evidence 汇总为 scorer version。

## 可直接借鉴的设计

- 把“脚本运行”记录成 pipeline graph，而不是只记录 Python 文件路径。
- 把每个 stage 的输入/输出 dataset 做 compact summary，避免 API 返回 raw URL 和 raw field value。
- 把 future cold attempt export 设计成 transform output：hot Postgres state 只保留 latest / compact view，append-heavy evidence 周期性进入 columnar export。
- 对 learning loop 保留 input window、model/scorer version、metrics output，而不是让自动学习覆盖旧参数。

## 本轮落地

`pipeline_lineage_summary.stage_graph.model = beam_pcollection_ptransform_lineage`，把 generated run 暴露为：

- inputs: samples / benchmark dataset
- transforms: profile / generate / evaluate / register
- outputs: benchmark rows / capture kind counts

这是 Beam-inspired compact graph，不是 Beam runtime。

## 后续改进

- 为 frontier state compaction、attempt retention、topic learning run 统一使用 `input_datasets` / `output_datasets` / `transforms` vocabulary。
- 将 benchmark quality、validation outcome、saved information scorecard 作为 pipeline output facets，而不是分散在多种临时 summary 里。
