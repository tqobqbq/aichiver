# OpenLineage

调研日期：2026-05-21

官方资料：

- https://openlineage.io/docs/spec/object-model/

## 与 WebArchiver 的关系

OpenLineage 的核心对象是 `Job`、`Run` 和 `Dataset`。官方 object model 强调：lineage backend 主要通过 job 观测 dataset 的输入/输出关系，并可把多平台 job observations 编织成 lineage graph。

这对 WebArchiver 的第三条主线很直接：AI 生成站点爬虫不是一次性脚本文件，而是一个从 sample/profile/generate/evaluate/register 到 capture/structured table 的数据管道。平台需要能回答：

- 哪个 generated run 消费了哪些 sample / benchmark dataset。
- 哪个脚本版本写出了哪些 capture kind 或结构化表。
- 哪些字段质量、schema validation、repair attempt 属于同一次 run。
- API payload 不能为了 lineage 暴露 raw URL、raw field value 或 prompt/completion。

## 可直接借鉴的设计

- `Job`：对应 `generated_script:{script_id}`、frontier strategy version、crawl job、background maintenance task。
- `Run`：对应 `generated_script_runs.id`、frontier attempt、worker tick、replay export task。
- `Dataset`：对应 `samples_json`、benchmark dataset、`generated_script_run_benchmarks`、capture tables、script-owned structured tables、cold attempt export。
- `Facets`：对应 provider/model/wire_api、schema summary、quality metrics、capture kind counts、retention / compaction limitations。

## 本轮落地

`src/webarchiver/application/generated_runs.py` 新增 `pipeline_lineage_summary`：

- profile: `openlineage-beam-inspired-generated-run-lineage-v1`
- 只汇总 job/run/input/output dataset 和 stage graph。
- 不返回 raw URL 或 raw field values。
- 当前只是 compact API summary，不是 OpenLineage event emitter。

## 后续改进

- 给 script-owned structured table 写入 `_wa_lineage_json` 时复用同一 job/run/dataset vocabulary。
- 给 frontier attempts 和 cold exports 增加同构 lineage summary，避免千亿次抓取后的 operator 只能查 raw attempt JSON。
- 如后续接入 Marquez/OpenLineage backend，再新增异步 event emitter；不要让请求路径同步发 lineage event。
