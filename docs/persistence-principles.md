# 持久化原则

PostgreSQL 保存身份、关系、调度结果、治理事实，以及脚本选择的结构化/文本记录；
Artifact/object storage 保存平台 capture 响应和脚本显式选择的对象；在线主题模型保存为本地
WAFT 文件。不要因为某个 worker 需要协调下一步，就把每个瞬时决定扩张为数据库表。

## 必须持久化的事实

- URL 与域名身份：`apex_domains`、`full_domains`、`get_urls` 和 `post_urls`。
- Capture 与 payload 引用：`get_captures` / `post_captures`、`request_bodies`、
  `artifacts` / `artifact_files` 及其直接 URL/domain/content-type 关系。回放从这些事实按精确
  URL 身份查询，不保存派生 replay projection 或专用查找表。
- GET frontier 的结果事实和完成水位：评分、抑制、attempt/success 摘要保存在
  `get_urls`，`sweep_state` 保存 id-watermark；不得改成持久优先队列或 URL 状态机。
- 主动计划：`crawl_plans` 保存 schedule、status 和 failure/degraded facts。它与 GET sweep
  分离，当前没有跨 scheduler claim lease。
- 主题审查：`topic_page_labels`、`topic_term_candidates` 及其紧凑证据。FTRL 权重和
  digest-bound calibration sidecar 位于 `frontier_model_path`，不是数据库训练事件流。
- 脚本与 Site-AI 治理：codebook、`crawler_scripts`、script trials、captures、artifacts、
  route-package / Site-AI package、trial 和 record-view facts，以及必要的 apex session、
  credential 和 proxy facts。
- 当前控制台：`runtime_settings` 是已挂载 `/api/settings` 的白名单运行时覆盖，密钥和连接串
  禁止写入。`llm_jobs` 保存可恢复的受控文件 rewrite 生命周期，由单实例后台 worker 认领，
  candidate/diff 留在受限 draft 目录；`human_labels` 以 append-only 事实保存四类人工判断。
  除 Topic Relevance 的既有学习链路外，没有明确消费者的标签不得描述为会改变模型或调度。

被动 routed capture 必须保存一份平台拥有的 source-response Artifact 与 provenance；平台不再自动
生成第二份 useful-payload 或 batch Artifact。除此之外，Site-AI 的持久化是生成脚本的显式选择：
完整 `record_json`、自定义表 JSON/JSONB/TEXT、正文、raw HTML 和 `store_artifact` 都是合法接口。
类型、SQL 安全、trial 隔离、事务和引用完整性约束仍然有效，但平台不按 payload 语义或大小强制
Artifact indirection，也不要求用 batch Artifact 搬运数据库记录。

## 保持易失或按事实重建的状态

- GET sweep 的 FIFO、在飞集合、完成缓冲、fast-feedback lane、pending feature cache 和概率
  controller；它们由 `get_urls` 与 `sweep_state` 重建。
- 候选发现的 source-target edge、anchor/DOM 诊断和概率拒绝；当前不保存通用 link graph。
- 网络 response reuse、短期资源 body、通用执行/选择审计和 AI agent transcript。需要长期保留
  的结果应落到真实 script、trial、capture、package、record/custom-table 或 artifact fact。
- body/content search document；当前搜索是 metadata-only。
- proxy 选择的短 TTL/LRU 顺序和单次请求协商；durable pool、sticky assignment 和 capture
  实际 proxy 引用仍保存在现有事实表。

平台限速 counter 是明确的共享协调事实，保存在
`apex_rate_limit_windows`；所有平台 transport 以数据库时钟和 per-apex
transaction advisory lock 原子结算。内存版 `ApexThrottle` 只保留给测试和显式注入。

## 正确性与精简规则

- 正确性优先于吞吐和表面完整度。证据不足时可以整组不写入；不得生成错误的 capture、
  artifact 或跨记录引用。
- Capture 结算直接指纹校验 capture、URL/domain、request body、Artifact 和 content-type
  关系。GET 回放先用现有 `get_captures.url_id` 取得 k 个已完成候选，再以 O(k) 选择目标秒
  最近的 capture；不为这个单实例查询复制一份可漂移的投影。
- 不做页面正文去重，不添加 `content_signature`、SimHash、duplicate reward 或相似页面唯一
  索引。Artifact 的 `(size_bytes, content_hash)` 完全字节复用和同批 canonical URL 去重
  不属于页面正文去重。
- 平台只持久化通用治理与必要事实；站点特化状态优先附着在脚本和其真实 durable object，
  不增加通用占位表、空 service 或兼容 facade。
- 不为旧数据模型、旧路由或已删除概念保留兼容表；删除持久概念时同时删除 route、service、
  tests 和 docs。WARC/WACZ 也不是待启用的持久化目标。

## 已接受的实现边界

trial URL 数量配额已由 owner 明确推迟，不属于当前持久化需求。当前
`blocked_trial_quota` / `trial_quota_exhausted` 名称和 trial 计数字段都不能证明存在配额门；
未来若重新提出配额，必须作为新需求评审真实计数、并发结算和最小共享事实。

新增表之前必须回答：这是人、回放或恢复路径之后必须读取的 durable fact，还是只帮助当前
worker 安排下一步？只有前者默认进入 schema；跨进程协调等明确需求是例外，但也只保存能
保证正确性的最小共享事实。
