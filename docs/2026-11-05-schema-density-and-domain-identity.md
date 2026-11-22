# 2026-11-05：主域身份、账号与表密度调整

本轮基于当前工作树审查平台表、实际读写路径与 SDK 合同。目标是减少重复身份、无消费者的字段与索引、
大表统计扫描和失败证据汇总的内存占用。项目继续使用 PostgreSQL 18 与唯一 fresh schema，不保留旧字段、API 或 SDK 参数兼容层。
本文件记录本轮决定及证据，不替代或改写旧实验结论。

## 用户确认的边界

- 规范化域名文本只在 `apex_domains` 保存一份，其他结构化持久引用使用整数。
- `SiteAccount.site` 改为 `apex_domain_id`，文本账号别名改为 16 位数字账号。
- `ApexDomain.success_count/failure_count` 改为 32 位。
- 此前发现的其他优化由本轮决定并同步实现，模型、流程、SDK、prompt 和现行合同一起调整。
- `CaptureRequest` 暂时不改；保留同一个 package 的多个定时函数独立调度。

## 已采用的结构与流程

| 项目 | 当前决定 | 原因与影响 |
|---|---|---|
| 主域身份 | `apex_domains(id, apex_hostname UNIQUE, ...)` 是唯一主域文本登记处 | 账号、限速和绑定计划直接引用现有 ID，不新增域名码表 |
| 账号 | `(apex_domain_id INTEGER FK, account_id SMALLINT)` 复合主键 | 账号槽由脚本选择，范围 `0..32767`，SDK 默认 0；不另存别名、sequence 或名称映射 |
| 主域计数 | success/failure 使用 INTEGER | 单列精确累计上限 `2_147_483_647`；不增加饱和、分段或溢出补偿机制 |
| 限速 | policy 以 apex ID 为主键；window 以 `(apex ID, duration)` 为主键，两者均 FK | 每次显式 GET/POST 按目标 URL 解析 ID，独立 CDN 请求使用其自身主域，重定向沿用本次预约 |
| 附加主域绑定 | `llm_jobs.apex_bindings` 只保存 `apex_domain_id/from_package_id` | API 读取时投影域名；提交计划与 activation 的归属核对职责保持分离 |
| 当前标签 | `topic_page_labels.url_id` 直接作主键 | 删除独立 ID、sequence、重复 UNIQUE 以及无查询消费者的 recent 索引；标签 API/审计使用 URL ID |
| 页面价值结果 | 删除 `authority_label_id` | 该字段没有生产消费者，不再携带冗余身份；值、来源、类别概率和模型 lineage 继续保留 |
| URL 状态 | 删除 `last_processing_success_at`，按 8/4/2/bool/varlena 排列 | 该时间只服务被删除的全库成功计数；调度使用的完成次数、processing attempt 和 fetch facts 保留 |
| 默认包失败事件 | 删除恒为 0 的 package_id 与 pending 索引前导列 | 该表只服务 Package 0；其他 package 继续由自己的诊断 job 保存错误 |
| 失败汇总 | 按批流式读取，按错误签名累计，每组保留两条摘要样本 | 不再把整小时完整事件及分组成员列表同时装入内存；数据库完整证据不删减 |
| Authoring thresholds | PostgreSQL INTEGER[]，API 严格整数数组，`[]` 关闭阈值自动生成 | 删除自制逗号字符串编解码；界面保留逗号分隔编辑并在边界转成数组 |
| 展示统计 | URL 规模读取 catalog 估值，小型控制表仍精确统计 | 取消 URL/state 的 total/suppressed/failed 扫描；未知估值为 null，不伪装成零 |
| run-topic | 只返回本轮 phases 与执行状态计数 | 删除调用结束时全库 URL/成功 URL/Capture COUNT，不为展示额外保存成功时间字段 |

域名引用的约束不禁止完整请求 URL、原始诊断证据或 API 响应中出现域名；这些内容不是第二套结构化域名身份。
`CaptureRequest` 的原始输入与回执保持原样。

## 主域身份与业务事务分离

`db.apex_identity` 统一登记主域。缺失主域身份由独立短事务提交，后续业务事务和限速连接使用同一个已提交的 ID。
这样 validation 的 prepare 不会先创建一个未提交主域，再让 trial 的独立配额连接等待该行。

这项独立提交只建立中性身份及默认 Package 0 归属，不创建 frontier URL、不排队 authoring，也不提前发布专用 package 绑定。
validation、Reject 或 Cancel 可以留下该主域身份；账号、限速策略、full-domain/URL/Capture、package 业务与发布事实仍遵守
原有 SDK 阶段或根事务边界。HTTP 配额继续独立预约，成功/失败计数由实际结算更新。

SDK 的 `urls.resolve_apex(url)` 返回整数主域 ID，不准入 URL。账号优先使用 request 已携带的 ID；没有现成 ID 时显式解析。
`auth` 自身不登记主域，整数账号槽与登录用户名分离，支持多账号与仅 Cookie 的账号；完整 Cookie 元数据仍保留。

`bind_apexes` 提交计划时登记缺失身份，持久计划只引用整数。activation 再核对原 package ID 并原子迁移绑定。
prepare 可以引用主域身份，但不能假定候选包绑定已生效。API 中可读域名通过现有主域表取得。

限速仍按每次显式请求的目标 URL 选择主域，重定向沿用本次预约；数据库语句时间、override 和全部窗口在一次查询中读取。
身份登记、advisory lock、预约写入及提交仍各有明确职责，不改成易失的进程内配额。

## 展示与协议

Overview/Crawl 的 `counts.frontier` 为 `{"estimated_total": number | null}`。估值来自 `pg_class.reltuples`，
未知值返回 null。UI 显示 “About N URLs” 或 “URL estimate unavailable”；逐 URL 的抑制、失败与最近状态仍在 Crawl 显示。
共享展示缓存 TTL 为 60 秒，Refresh counts 只重读 catalog 和控制表，不触发 ANALYZE 或大表精确 COUNT。
Updated 时间表示这次读取的时刻，不表示 PostgreSQL 刚重新采样估值。所有展示数字均不参与调度、审核或发布判断。

`run-topic` 返回 `topic/elapsed_seconds/phases`，阶段结果已有本轮 outcomes 与状态计数；不返回全库 `totals`。
删除的 `last_processing_success_at` 曾隐含“topic reset 后是否完成”的展示指标，该指标一并取消，
不把历史累计完成次数冒充相同语义。topic reset 继续保留调度使用的累计完成次数和 fetch facts。

## 保留的设计与未扩展范围

- `Artifact.id` 继续编码永久文件号和偏移；`content_key` 继续表达内容身份与长度。两个索引服务不同查找路径。
- `ArtifactFile(id, written_bytes)` 保留。即使文件不删除，尾部更新、事务回滚和 sequence 空洞也不允许用数据库行下标替代 ID。
  不引入单行数组或外部定长元数据文件及额外提交协议。
- `CaptureRequest` 的输入、恢复、等待和终态回执不变，不在本轮清理正文或调整保留策略。
- `CrawlPlan.task_name` 保留实际函数名，多函数独立周期、schedule version CAS 与 deferred 调度继续保留。
- `apex_blacklist` 继续使用独立 membership 表；GetUrl/GetUrlState 热冷拆分、learning_capture_id 的证据有效性语义不变。
- 不新增标签来源组合码本，不压缩 Git OID，不扩展 Scene 编码。本轮没有足够的基数或性能依据证明这些额外映射划算。
- 不改变 `archive.store(if_changed=...)` 的历史语义；扩大条件复用会丢失新的观测时间，因此不做统一默认改写。
- GLOBAL_NOTES 和 script-design-principles 不作为平台 schema 手册；本轮接口与事务变化进入 SDK、prompt 和现行合同。

## 已完成的验证

以下是本轮相关子集在当前工作树上的实测结果，不能替代最终整合验证或真实站点/模型实验：

| 验证 | 结果 |
|---|---|
| 标签、processing、展示统计、Operator 与相关 SDK 单元测试 | 384 passed |
| 隔离 PostgreSQL 的展示统计、标签覆盖、frontier 结算与学习流 | 51 passed |
| overview/crawl/review 与共享刷新交互前端测试 | 57 passed |
| TypeScript 与 Vite production build | 通过 |
| 上述修改文件 whitespace 检查 | 通过 |

整合阶段已完成以下检查：

- 前端全量测试 209 passed，production build 通过。
- 已按当前模型重建并初始化平台数据库；2 份完整 LLM 配置和 10 项场景策略经 API 导出、恢复并读回比对一致。
- 新库启动真实 App lifespan，readiness 为 ready；overview、LLM config 和 authoring policy API 均返回 HTTP 200。
- 后端全量 unit/contract 检查完成：5 个旧 mock/链接断言失败已修正，限速单元测试与全部 contract 复跑通过；其余用例在全量运行中通过。
- PostgreSQL 全量检查完成：2 个旧 archive 回滚断言已按独立身份提交边界修正，归档与限速相关 12 项复跑通过；其余业务用例在全量运行中通过。
- Firefox 的连接错误定位为继承本机代理后 loopback 请求收到代理 503，测试服务器未收到请求。仅在测试浏览器启动环境去除代理变量，保留全部网络隔离断言；Chromium/Firefox 完整用例均通过，生产浏览器行为不变。
- 新增 SDK `urls.resolve_apex` 集成测试通过：跨子域身份归一、身份独立可见、验证业务/账号回滚、不创建 URL/frontier/job。
- authoring sandbox 配额与 SDK reference 工具的 5 项定向测试通过，当前工作树 `git diff --check` 通过。

本地配置已切换到新库 `aichiver_schema_20261104t172057z` 和运行目录 `data/runtime-20261104t172057z`。
旧实验库与目录保留。配置导出/恢复、建库、schema 读回、真实应用检查和验证记录归档于
`/root/.local/state/aichiver/schema-rebuild/20261104T172057Z`，独立于运行目录；其中含配置的文件限制为仅当前用户可读。

在显式测试数据库中使用事务内临时表，比较 GetUrlState 的代表性行长度，没有执行负载测试：

| 样本 | 原布局 | 仅重排列序 | 删除字段后的最终布局 |
|---|---:|---:|---:|
| 初始状态，可空列为 NULL | 60 B | 58 B | 58 B |
| 字段均有值，含抑制文本 | 112 B | 110 B | 106 B |

这些值来自 `pg_column_size(row)`，表示该样本的 tuple 长度。页内 MAXALIGN、空值分布、空闲空间与索引会影响实际磁盘大小，
不能直接按每行 2/6 字节乘总行数宣称收益。原热冷拆分 benchmark 的数字仍只证明原测试基线。

## 部署

本轮已由当前代码重建并初始化唯一 fresh schema，完整 LLM 配置与场景策略已通过 API 恢复并读回核对。
后续重建操作见[本机指南](setup-local.md#检查与重建)；旧生成脚本不能依赖旧字符串账号接口。
历史实验日志、冻结输入和验收证据保留在运行状态目录之外，不改写旧实验结论。
