# 持久化原则

PostgreSQL 只保存最小身份、关系、调度和当前协调事实，以及 package 明确选择写入的数据。Artifact/object
storage 只保存 package 明确提交的 bytes 或显式 archive capture。一次普通 Site-AI fetch、解析结果和
`router.run` 返回默认只存在于当前 invocation 内存。

## 平台必要事实

- `apex_domains`、`full_domains`：域名身份及 apex current/pending/waiting；
- `get_urls`：显式提交的 GET frontier 身份、评分、抑制和最近 attempt/success 摘要；
- `post_urls`：显式登记或 POST archive capture 所需的 fire-once endpoint 身份；
- `sweep_state`：GET id-watermark 完成水位；
- `sweep_completions`：当前轮次中尚未被水位消费的 `success/failed/cancelled` 结算证明；
- `crawl_plans`：`apex_domain_id + logical entrypoint` 的 schedule/cursor 事实；
- `site_ai_packages`：稳定 package ID、`updating/active` 和时间；
- `llm_jobs`：当前未完成 workflow/delete 的最小 state、target、latest instruction、digest和 claim fencing；
- `runtime_settings`：有类型的非秘密运行默认/override；
- topic labels/term candidates 和必要的限速/session/proxy/credential 协调事实。

`llm_jobs` 不是审计历史。candidate source、diff、trial内容、LLM transcript和逐次错误不进数据库；job
结算并完成外部清理后删除。

package 表不保存 apex、hostname、manifest、文件、Git OID、version、验证次数、failure reason、审核
history或软删除标记。数据库也不保存逐文件 registry、逐 trial event或统一 record view。

## 显式 archive capture

只有明确调用 durable archive-capture API 才写：

- `get_captures` / `post_captures`；
- `request_bodies`；
- `artifacts` / `artifact_files`；
- 对应 URL/domain/content-type 关系。

这些关系在一个 transaction 内结算。公开 `/render/{unix_seconds}/{original_url:path}`、Timemap/Timegate
和资源 replay 只读取已保存数据；未匹配时本站失败且不回源。平台不为 replay 复制统一 record、locator、
派生 URL-key projection 或 package provenance。

URL 只以 `canonical_wire_url` 写入和读取。平台不保存或查询 Unicode 旧 representation、percent-decoded
候选或 `equivalent_persisted_urls`，也不在读取时聚合多个等价 URL row；fresh canonical identity 是唯一真相。

Artifact 只按 `(size_bytes, content_hash)` 复用完全相同的 bytes。这不是页面正文去重；不增加
`content_signature`、SimHash、duplicate reward或相似页面唯一索引。

## 普通 runtime 默认零写入

以下行为本身没有内容持久化：

| 行为 | 默认 durable effect |
|---|---|
| `ctx.http` / `ctx.browser` fetch | 无内容写入；仅 helper 限速/资源协调事实 |
| package 自建网络 client | 平台不创建内容事实，也不提供 helper policy 保证 |
| `router.run` 返回 | 无 |
| 日志/异常 | 仅有界运行诊断，不可装载响应正文绕过本原则 |

只有 package 主动调用才写：

| 调用 | durable effect |
|---|---|
| `submit_url` | GET frontier identity/discovery；不保存当前 response |
| `store_artifact` | 指定 bytes 和 Artifact metadata；不创建 capture/record |
| archive-capture API | 明确请求的 replayable URL/body/capture/Artifact graph |
| `ctx.db` | package 明确给出的 transaction 内 SQL |

成功不要求创建 URL、capture、Artifact、record 或 provenance。平台不能因为 response太大、审查方便、
历史重提取或统一 UI而强制 Artifact indirection或通用 record backend。

## Transaction 与外部效果

Validation 中 `prepare` 和 `trial` 共用一个 PostgreSQL transaction，结束时始终 rollback。普通 runtime
和正式 prepare只有在返回、边界校验、ingress关闭、进程/RPC清空都成功后才尝试 COMMIT。

Rollback 不能撤销：

- 网络和外部服务请求；
- 外部数据库/对象存储写入；
- PostgreSQL sequence 的 `nextval/setval` 或 identity取号；
- 已经产生但平台不知道结果的外部 effect。

COMMIT 回包不确定不能记成 rollback；相关 workflow/runtime 返回 indeterminate，停止后续 DB-dependent
流程并在恢复后重读 durable state。重试可能重复已经提交的数据库或外部效果，不提供 exactly-once。

## 易失或可重建状态

- GET sweep 的进程内 queue、in-flight、fast-feedback lane和已提交 marker 通知 buffer；
- 候选发现的 source-target edge、anchor/DOM诊断和概率拒绝；
- 普通网络 response、package返回、render中间结果和 agent transcript；
- candidate workspace；由未完成 job + digest协调，不作为数据库 blob；
- immutable runtime export；由 accepted ref重建；
- proxy选择的短 TTL/LRU 和单次网络协商；
- metadata-only search之外的正文索引。

非零 accepted source 的 durable bare Git不是易失缓存。它与项目数据库必须作为协调备份/恢复单元；
runtime directory不能替代 ref成为源码真相。

## 删除与数据归属

删除 package只结算治理引用、运行 frame、runtime和Git ref，不自动删除、迁移或归档任何业务表/数据。
平台不保存“表属于哪个 package”的元数据，因此也不能安全猜测清理范围。业务数据清理由明确 SQL、
accepted `prepare` 或独立人工操作完成。

## Fresh-schema 规则

项目尚未投入运行，只维护唯一 fresh baseline。不要增加旧表兼容读取、双写、backfill、downgrade、
shadow index、同义注册表或旧目录迁移工具。删除一个持久概念时应同时删除其 model、route、service、
test和现行文档消费者，而不是换个名字保留。

新增 durable state 前必须回答：它是 crash/recovery、路由、调度、人工动作或 replay之后必须读取的
共享事实，还是只帮助当前 worker安排下一步？后者默认保持易失；前者也只保存保证正确性的最小字段。

`sweep_completions` 是这个规则的窄例外：它不是 URL state machine、attempt history或结果表，只含
`(round_number, url_id, kind)`。RUN success 的 URL 摘要与 marker 跟 package authored effects 在同一
transaction提交；普通失败的 URL 摘要与 failed marker、waiting/updating 的 cancelled marker分别在
平台 transaction提交。cursor flush先复核 marker，再在同一transaction推进连续水位并删除已消费
marker。DB/COMMIT结果不确定时不产生内存完成通知，也不推进水位；若 COMMIT 实际已成功，重启从
marker恢复而不重复运行 package。
