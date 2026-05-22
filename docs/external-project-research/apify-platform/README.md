# Apify Platform

## 基本信息

- 类型：成熟商业爬取/自动化平台
- 主线归属：主线 2，同时影响主线 3
- 官网文档：<https://docs.apify.com/>
- 关联开源基础：Crawlee、Apify SDK、Actor ecosystem

## 为什么纳入

- 它不是开源主系统，但公开了足够多的平台边界：
  - Actor run lifecycle
  - Request Queue
  - Dataset
  - Key-Value Store
  - Webhooks
  - scheduling / run control
- 这些都是 WebArchiver 未来从“单应用”升级成“可运营抓取平台”时会碰到的真问题。

## 公开资料里的实现框架细节

- 核心运行单元是 Actor。
- 配套持久对象拆得很明确：
  - Request Queue：待抓请求
  - Dataset：结构化结果
  - Key-Value Store：运行配置、状态、二进制或中间件数据
- 支持 webhook 驱动的异步任务完成通知。
- 支持定时和平台级 job orchestration。
- 与 Crawlee 结合后，常见模式是：
  - queue 驱动 crawl
  - actor run 隔离执行
  - dataset 存结果
  - webhook 驱动下游流程

## 与 WebArchiver 的相同点

- 都不是简单爬虫库，而是平台化方向。
- 都需要“运行单元”和“持久对象”的显式分层。
- 都需要把抓取执行和后续处理解耦。

## 与 WebArchiver 的关键差异

- Apify 更偏多租户通用抓取平台，不以归档证据和 replay 为中心。
- Apify 的 Actor 模型更开放，而 WebArchiver 需要更强的治理和信任晋升。
- WebArchiver 还要处理 capture artifact、render_view、WARC/export 等归档问题。

## 对本项目的启发

- WebArchiver 后续可以把以下对象做得更清楚：
  - crawl job / run
  - frontier queue
  - structured result sink
  - run metadata store
  - completion / failure webhook or event
- generated script 和 route package 的 trial/accepted 运行，也可以借 Actor 风格的 run lifecycle。
- 异步作业、webhook、状态轮询接口，都值得逐步补齐。
- 本轮已借鉴为 generated run 的 `platform_storage_summary`：把现有 `samples_json` 视为 input store，把 `generated_script_run_benchmarks` 视为 default dataset / result sink，把 profile / generation / evaluation / lineage JSON 视为 key-value-style metadata store。
- `platform_storage_summary.profile=apify-inspired-generated-run-v1` 会汇总 `default_dataset.item_count`、`successful_item_count`、`failed_item_count`、`capture_result_count`、`capture_kinds`，并标明 `default_request_queue.source=benchmark_dataset` 或 `inline_trial_urls`。
- 这仍不是 Apify Actor runtime、webhook 系统或异步 request queue；它只是让 generated-script run evidence 按 input / dataset / key-value metadata / request source 分层，便于后续升级。

## 建议优先借鉴

1. run lifecycle 作为平台一等对象。
2. queue / dataset / kv-store 风格的对象分层。
3. 异步执行与回调通知边界。

## 参考资料

- <https://docs.apify.com/platform>
- <https://docs.apify.com/platform/storage/request-queue>
- <https://docs.apify.com/platform/storage/dataset>
- <https://docs.apify.com/platform/storage/key-value-store>
- <https://docs.apify.com/platform/actors>
