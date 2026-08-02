# 持久化原则

PostgreSQL 只保存最小身份、关系、调度、治理和安全协调事实，以及脚本显式选择写入的
结构化/文本记录；Artifact/object storage 只保存脚本显式选择的对象或 archive capture。
Site-AI 的普通 fetch、codec 输出和渲染结果默认是内存态。不要因为回放、审查或某个 worker
可能需要证据，就把一次执行的内容或瞬时决定扩张为数据库行、Artifact 或通用投影。

## 必须持久化的事实

- 显式登记的 URL 与域名身份：`apex_domains`、`full_domains`、`get_urls` 和 `post_urls`。普通
  fetch 本身不创建这些行；frontier 提交、apex 治理或显式 archive capture 才建立相应身份。
- 显式 archive capture 与 payload 引用：只有脚本明确选择持久归档时，才保存
  `get_captures` / `post_captures`、`request_bodies`、`artifacts` / `artifact_files` 及其直接
  URL/domain/content-type 关系。回放只覆盖这些显式事实，不保存派生 replay projection。
- GET frontier 的结果事实和完成水位：评分、抑制、attempt/success 摘要保存在
  `get_urls`，`sweep_state` 保存 id-watermark；不得改成持久优先队列或 URL 状态机。
- 主动计划：`crawl_plans` 保存 schedule、status 和 failure/degraded facts。它与 GET sweep
  分离，当前没有跨 scheduler claim lease。
- 主题审查：`topic_page_labels`、`topic_term_candidates` 及其紧凑证据。FTRL 权重和
  digest-bound calibration sidecar 位于 `frontier_model_path`，不是数据库训练事件流。
- 脚本与 Site-AI 治理：`site_ai_packages` 的最小 package 状态与 trial 成功计数、
  `apex_domains.site_ai_package_id` 路由关系，以及必要的 apex session、credential 和 proxy facts。
  `crawler_scripts`、`script_trials`、`site_ai_trial_runs` 和 `site_ai_record_views` 不属于目标 schema。
- 当前控制台：`runtime_settings` 是已挂载 `/api/settings` 的白名单运行时覆盖，密钥和连接串
  禁止写入。`llm_jobs` 保存可恢复的受控文件 rewrite 生命周期，由单实例后台 worker 认领，
  candidate/diff 留在受限 draft 目录；`human_labels` 以 append-only 事实保存四类人工判断。
  除 Topic Relevance 的既有学习链路外，没有明确消费者的标签不得描述为会改变模型或调度。

普通 fetch 不得自动创建 domain/URL、capture、request body、Artifact、record 或 package
provenance。脚本只有调用 `submit_url`、持久 archive-capture API、自定义表 API、
`store_artifact` 等显式能力时才产生 durable effect；也可以什么都不保存。平台不得以 source
Artifact、通用 record/index、batch Artifact 或 locator 作为所有 package 的必经层。脚本显式
写入时，类型、SQL 安全、trial 隔离、事务和引用完整性约束仍然有效。

## 保持易失或按事实重建的状态

- GET sweep 的 FIFO、在飞集合、完成缓冲、fast-feedback lane、pending feature cache 和概率
  controller；它们由 `get_urls` 与 `sweep_state` 重建。
- 候选发现的 source-target edge、anchor/DOM 诊断和概率拒绝；当前不保存通用 link graph。
- 网络 response reuse、短期资源 body、普通 Site-AI fetch/codec/render 结果、通用执行选择审计和
  AI agent transcript。执行结果允许在返回后消失；只有脚本或明确治理工作流主动选择的紧凑结果
  才进入 custom table、显式 archive capture、Artifact 或既有 job 状态。
- body/content search document；当前搜索是 metadata-only。
- proxy 选择的短 TTL/LRU 顺序和单次请求协商；durable pool、sticky assignment 和 capture
  实际 proxy 引用仍保存在现有事实表。

平台限速 counter 是明确的共享协调事实，保存在
`apex_rate_limit_windows`；所有平台 transport 以数据库时钟和 per-apex
transaction advisory lock 原子结算。内存版 `ApexThrottle` 只保留给测试和显式注入。

## 正确性与精简规则

- 正确性优先于吞吐和表面完整度。默认不写内容；脚本显式选择写入时，不得生成错误的 capture、
  Artifact 或跨记录引用。
- 显式 archive capture 的结算直接指纹校验 capture、URL/domain、request body、Artifact 和
  content-type 关系。GET 回放先用现有 `get_captures.url_id` 取得 k 个已完成候选，再以 O(k)
  选择目标秒最近的 capture；不为这个可选查询复制一份可漂移的投影。
- 不做页面正文去重，不添加 `content_signature`、SimHash、duplicate reward 或相似页面唯一
  索引。Artifact 的 `(size_bytes, content_hash)` 完全字节复用和同批 canonical URL 去重
  不属于页面正文去重。
- 平台只持久化最小治理、调度和安全协调事实；站点特化状态是否 durable 由脚本决定，不增加
  通用占位表、record backend、空 service 或兼容 facade。
- 不为旧数据模型、旧路由或已删除概念保留兼容表；删除持久概念时同时删除 route、service、
  tests 和 docs。WARC/WACZ 也不是待启用的持久化目标。

## 已接受的实现边界

trial 只在 `site_ai_packages` 保存聚合成功计数和紧凑失败状态，不保存逐次 trial/capture 行。
trial URL 数量配额仍未成为独立需求；`blocked_trial_quota` / `trial_quota_exhausted` 历史名称不能
证明存在逐 URL 配额门。未来若重新提出配额，必须评审真实计数、并发结算和最小共享事实。

新增表之前必须回答：这是人、回放或恢复路径之后必须读取的 durable fact，还是只帮助当前
worker 安排下一步？只有前者默认进入 schema；跨进程协调等明确需求是例外，但也只保存能
保证正确性的最小共享事实。
