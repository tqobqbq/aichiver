# 需求与框架总览

本文是 Aichiver 的最高仓库级产品需求与工程约束入口。实现组合见[架构](architecture.md)，数据语义见
[持久化原则](persistence-principles.md)，代码归属见[仓库结构](repository-structure.md)，执行细节见
[Package Runtime 合同](site-ai-package-runtime-contract.md)。

## 权威与工程原则

1. 用户最新明确指示优先于仓库文档。仓库文档冲突时依次采用本文、架构、持久化原则、仓库结构。
2. 领域合同细化上位原则；已确认决定应进入现行合同，历史计划和报告只证明其对应基线。
3. 当前代码若落后于已确认需求，须登记到[现状与债务](current-state-and-architecture-debt.md)，不能反向改写需求。
4. 项目尚未投入运行，只维护 fresh PostgreSQL 18 baseline；不建立旧 schema、import、HTTP API 或 package 入口兼容层。
5. 数据正确性优先。数据库或 COMMIT 状态不确定时按具体业务事实恢复，不能凭进程内结果假定成功或回滚。
6. 删除无消费者的机制，保持唯一事实 owner；行为完成门通过后再单独机械搬迁目录。

## 最小机制与严格 Hash 禁令

- 默认禁止新增 SHA-256、其他 cryptographic hash、digest 或 fingerprint。日志标签、报告去重、模型比较、普通缓存、短名称、
  重复展示、Prompt、LLM输出、工具响应和知识笔记均不得为方便重新计算摘要。
- 现行批准例外只有：Artifact内容身份、URL request-target身份、Git object identity、持久审计中对可恢复session/capability ID的
  不可逆假名化，以及无法由数据库revision/唯一约束表达的真正并发CAS。
- 新用途必须先在本文或对应上位领域合同中说明被保护的不变量、碰撞处理、持久位置和测试；在获得该批准前，即使已有代码和测试，
  也属于代码债务而不是事实上的新例外。
- 已有 Artifact `content_hash`、URL `path_digest` 和 Git OID 不得再复制为第二套业务身份。candidate/package revision只使用Git
  commit OID，不建立candidate digest、package tree digest、runtime tree digest或平行source fingerprint。
- 优先删除无价值机制或直接比较结构化原值。现有未批准用途的分类与处置入口见
  [现状与债务](current-state-and-architecture-debt.md)。

## 产品范围与数据基线

Aichiver 面向论坛、博客和个人站点，提供显式网页保存、可恢复主题 frontier 和完整 Site-AI package authoring。
package 拥有站点抓取、发现、自建业务表、归档、render、periodic task 和可选 frontend。平台保存最小 identity、
调度、发布和必要结算事实。

浏览器扩展已于 2026-11-06 纳入待实现需求，确认边界见下节。WARC/WACZ、统一 record backend、编号 crawler、
逐 trial 历史、通用页面正文去重和旧 generated-script 控制面不属于当前产品。

- PostgreSQL 18 与当前 ORM metadata 是唯一数据库基线，不使用 Alembic 或其他迁移链。bootstrap、reset 与测试共用
  `db/schema.py:create_schema`：`create_all` 加版本检查和 ProjectSecond 函数 SQL。
  平台数据库由当前代码创建，修改 schema 后重建，创建后不随意改动平台定义。不保留生产侧完整 schema 漂移审计或自动修复；
  建库正确性由建库和数据库行为测试验证，数据库真实约束及必要版本检查继续保留。
- 平台时间事实使用 ProjectSecond INTEGER，epoch 为 `2026-08-01T00:00:00Z`。
- GET/POST Capture 是两个 namespace，跨层传递 `CaptureRef(kind, id)`；浏览器 JSON 的 ID 使用 canonical 十进制字符串。
- Artifact ID 是永久 physical locator `(file_id << 40) | offset`；bootstrap 建立 ArtifactFile 0、空 Artifact 0 和 NUL 开头的 packfile 0。
- URL 使用 `canonical_wire_url`，fragment 不持久化。`path_digest` 是完整 canonical request target UTF-8 bytes 的 XXH3-128；
  命中后仍比较完整 path，碰撞时拒绝混淆身份。
- `get_urls` 保存冷 identity，一对一 `get_url_states` 保存 score、suppression、processing 和已提交 standard-fetch facts。
- 规范化主域文本只由 `apex_domains.apex_hostname` 持有，账号、限速和附加绑定计划使用整数主域 ID；完整请求 URL、
  原始证据与 API 展示仍可带域名。中性主域身份独立登记，不等于 URL 准入、专用 package 绑定或自动生成。
- `site_accounts` 使用 `(apex_domain_id INTEGER, account_id SMALLINT)` 复合主键；脚本选择 `0..32767` 的账号槽，SDK 默认 0，
  不存账号别名码表。`success_count/failure_count` 使用 INTEGER，单列精确累计上限为 `2_147_483_647`。
- `topic_page_labels` 直接以 `url_id` 为主键，每 URL 只保留当前标签；不另存 label ID 或维护 recent 索引。
- 正确性所需 PK/UNIQUE、必要 FK、CAS、codebook 和 Capture graph verifier 不得被进程缓存或无锁的先查后写替代；
  在数据库行锁或 advisory lock 下串行化的读后写可以承担互斥（见[持久化原则](persistence-principles.md#约束边界)）。

## 浏览器采集（已确认，待实现）

用户要求三个入口：上传页面及资源的响应正文和必要 header 信息、上传渲染后的页面、开启录制上传网络响应。
浏览器采集接受已解压、必要时已字符解码的响应表示；Content-Encoding/charset 必须描述实际保存的正文。
这个输入约定不改变现有宿主 HTTP transport 保留未解压实体的行为。

尽可能复用现有 URL、Capture、Artifact 与 Content-Type 结构。回放继续按请求身份和时间选取 Capture，资源地址只在
回放返回时改写，使用选中父 Capture 的时间继续查找子资源；不在归档时改写或覆盖正文。
不增加页面 Capture 分组、录制会话表、独立浏览器网络事件层或全局回放顺序，不采集截图。
插件采集时间应保留实际获取时间，不以上传时间代替。

首发浏览器、采集范围、渲染正文与源响应的共同存储、已取得响应的 package/宿主入库边界，以及 206/304、其他 HTTP 方法、
WebSocket 等支持范围仍需具体设计与取舍。此前的会话表、观察表、统一请求表与截图建议不构成已确认需求。
记录及执行顺序见[讨论决定](2026-11-06-browser-capture-decisions.md)和[执行计划](2026-11-06-browser-capture-execution-plan.md)。

## 应用与可信 Package

一个 deployment 只有一个单 worker `serve` 应用进程取得 coordinator leadership，拥有 AppResources、resident coordinator
和唯一 PackageRuntime。HTTP API、workflow、frontier、periodic 共用它；在线 CLI 只请求窄 operator HTTP API，
不暴露任意函数反射或通用 Runtime HTTP 接口。

提交前 `--validate` 目前保留短命独立 Runtime 和宿主资源，由 authoring turn 的进程树统一回收；不启动第二个 coordinator
或 Learning owner。它检查可继续编辑的候选目录，不替代提交后的 exact-commit validation。是否统一到 serve 属于需比较请求桥接、
锁、取消及环境差异后验证的架构调整，不作为可直接删除项，见[第六轮方案](2026-10-16-sixth-simplification-plan.md)。

主流程保留运行监督、共享资源、一致性、必要调度结算和发布；抓取、解析、发现、归档、periodic/frontend 业务尽量由
package 编排；默认流程的通用页面分析在宿主处理。每个 package 至多一个常驻脚本进程（Cell），从预热的模板进程 fork，加载 exact revision 后按 FIFO
启动写入口：process_url 并发上限为 router.PROCESS_URL_CONCURRENCY（默认 1），periodic 与 frontend action 独占执行。render、admission
与 frontend.read 是只读入口，不进入 FIFO，可与该 package 的任何调用并行。revision 只在启动 Cell 时解析，activation 与删除都在 drain
内退役 Cell。Cell 总数超过软目标时按 LRU 退役空闲 Cell，忙的 Cell 不退役；此外只在无响应取消/超时、崩溃、drain 和关闭时结束。AppResources 唯一持有 Engine/session factory、HTTP transport/连接池、
browser 管理器、Artifact storage 和 Learning 模型；Session 与阶段控制、cookie、browser context、scratch 和 cancellation
按并发任务隔离；子任务共用入口调用的 scratch。

宿主以 `register("name")` 注册接口，统一 SDK 以 `f = expose("name")` 声明代理；导入不通信，Cell 绑定进程的 client，
每次调用绑定调用令牌，宿主只接受当前调用的请求。package 没有 `ctx`：入口只收关键字业务参数，宿主能力全部是自动作用于
当前调用的 SDK 模块函数，`site_package_sdk.current` 提供本次调用的 scratch/resources/deadline。
每条连接使用单次 pickle 编码及 `send_bytes/recv_bytes`，按调用、任务和请求标识多路复用；固定 admission callback 一次带整批 URL，
可在原任务的事务上下文中继续调用 SDK，其他任务的请求独立处理。模块全局变量会在同一 Cell 的调用之间存活，
只能作为删除后不影响结果的缓存。
本轮不使用共享内存，不生成 `.pyi`；接口签名与说明服务于模型文档。纯计算保留在脚本侧。
详细决定及实施清单见[常驻脚本进程与无 ctx SDK](2026-10-07-resident-cell-runtime-design.md)。

package 是完全可信应用代码，可取得应用 DSN，导入标准库、第三方和 `aichiver.*`，访问网络、文件并创建额外连接或进程。
通过 prompt 要求脚本使用 SDK，不新增权限或安全校验。SDK 是易用接口；`db` 使用宿主阶段事务但不构成权限限制。
进程边界用于执行与清理，不保证秘密、网络或文件隔离。绕过 SDK 的效果不纳入受管理资源的清理保证。
生成的在线 package 代码不得调用 LLM。

生成脚本及生成过程中的工具调用不得删除、重命名或修改主项目创建的表结构，包括列、约束、索引及其所属序列；
可管理 package 自建业务表。受保护表名由代码根据 ORM metadata 生成并注入现有 prompt，不维护手写表名清单，
不增加 SQL 拦截或运行时 schema 巡检。数据访问仍遵循现有 SDK 与事务合同。

固定入口为：

| 文件 | 合同 |
|---|---|
| `router.py` | `select(url, function_name, kwargs)`，可返回协程，在 Cell 内选择对象并执行 |
| `lifecycle.py` | `prepare()`、`trial()`，可为协程，返回 `None` |
| `frontend.py`，可选 | 调用指定的公开模块函数 |
| `periodic.py`，可选 | 调用 plan 指定的公开模块函数；绑定 apex 的 plan 传入 `apex_id` |
| `frontend.json`，可选 | 解析 `name/static_root` 字符串，缺失即不注册 frontend |

router 在 Cell 启动时真实导入，需要的可选模块首次使用时导入。validation 对 exact source 真实 import 全部存在的固定入口，
执行 lifecycle；未被入口 import 的文件不另建检查清单。SDK 只有 `site_package_sdk` 一个稳定公共命名空间，
按需导入，保留默认 hooks、HTML/JSON/text 和 Learning；不提供 package 模板系列。Template Tree 已于 2026-11-22 删除：
全部归档的生成包和 agent 运行都没有使用过它。

## 事务、source 与更新

普通 live 运行按 SDK 阶段提交，包括 process_url、render、frontend 与 periodic；异常只回滚未完成阶段。
validation/admission/lifecycle 的业务写入保留外层事务。中性主域身份登记和 HTTP 配额使用独立短事务，
不随业务回滚撤销；账号、限速策略、URL/Capture、package 业务和发布事实仍遵守原有阶段或外层原子事务。
返回值须能在宿主 pickle 解码（builtin 与 SDK 值），在最终确认前完整传回；
不设类型白名单，返回失败不撤销此前阶段。业务调用处直接消费结果，再用自己的事务结算 processing/schedule。

package 提交与宿主后续结算之间允许崩溃，系统接受至少一次执行。package 使用站点原生 identity、唯一约束和幂等写法；
不建立通用 operation ledger。COMMIT acknowledgement 不确定不能当作零副作用；网络、文件、sequence、subprocess、
额外连接及持久 `current.resources()` 不随数据库事务回滚。

Package 0 首次修复发布前使用主项目源码和 `deployment` revision，之后使用数据库记录的 Git OID，不配置或计算源码摘要。发布源码使用共享 bare `packages.git`；数据库
`site_ai_packages.current_commit_oid` 是 current source 唯一事实。candidate、review、activation 绑定 exact commit，
Git refs 只维持对象可达性，commit export 可由 Git 重建。Frontend bytes 在发布时物化；当前请求路径不自动重建丢失文件，
只保留 current 文件，更新期间仍保留原 current，见[发布流程](rollout.md)。

validation 在一次性 Cell 执行 `prepare → trial → ROLLBACK`。人工接受后，activation 对 exact reviewed commit 执行
`prepare`，并与 current source、package/apex/job、frontend 和 prepare 注册的 periodic facts 同一 COMMIT。

已有 package 的 authoring/update、activation 和删除共用 `runtime.drain(package_id)`：退回未开始调用，等待已开始调用完成清理，
再退役 Cell 并保持 blocked；等待写调用期间的只读入口例外见 [Runtime 合同](site-ai-package-runtime-contract.md#drain更新和取消)。
路由状态由持久 job 阶段与运行故障暂停派生；普通更新的 reject/cancel 释放 writer，但不解除故障暂停。
activation 切换新 current 并解除故障暂停；退出 drain 后新调用才加载数据库指定的 current。
停止排队中的调用直接移出队列；运行中先协作取消调用与宿主操作，无响应时再结束 Cell。未提交事务回滚及清理完成后才报告停止，
已经提交的阶段保留。提交与取消裁决、清理和同 Cell 其他任务的影响统一遵循上述 Runtime 合同。

删除同步检查非 Package 0、无 current/pending apex、enabled plan 或 unfinished job 引用；提交数据库删除后再清理
refs、缓存和 resources。清理失败不恢复已删除 package，平台不猜测删除其自建业务表。

## URL、Frontier 与 Learning

URL 通过目标 package 的 exact `True` admission 后才进入 Frontier。未知 apex 使用 Package 0。同 package 的一批 URL 在本 Cell 回调一次，跨 package 按目标批量只读调用；每个目标调用独立于来源事务。

未处理 URL 按 `(frontier_rank, url_id)` 排序，并周期性从最佳 rank 重扫。复抓队列在固定 tail 内按 ID 顺序扫描已经处理的 URL，依 urgency 决定本轮是否抓取。两队列共享 queued/in-flight 排他状态；都有工作时按 `recrawl_share` 分配复抓机会。复抓保存开始时间、固定 tail、阈值、策略状态和安全完成水位。

默认发现按来源页是否可信及其在参照样本中的分位决定网页的优先层与准入。其余网页仍可由 URL/锚文本关键词、可信页之后的一次免费一跳或随机抽样准入；学习未启用时网页链接直接准入。资源和附件各有最低来源参照分位。明确提交的业务 URL 使用目标准入。重复发现仅改善已有 URL 的最佳来源分位、优先层和准入事实；响应类型纠正时另行检查资格。

宿主唯一持有静态多语言编码器和在线 Bayesian logistic 页面模型。已抓取网页提供正文和词表信号。模型输出相关概率及其在固定参照样本中的分位，不输出逐页不确定性；学习进度由按标注区块统计的模型级指标给出。包的 `learning` 接口只读。自动标注按 warm-up、value、random、audit 选样，有界 FIFO 按实际并发派发。人工与模型判断按 URL 保存当前的 direct/discovery、Capture 和来源；相同 Capture 的人工判断优先。strong 和 weak 作为相关训练目标，irrelevant 作为无关目标。模型不可用时仍可抓取，网页链接直接准入。

[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)及[当前策略](../config/topic-learning-policy.json)定义运行参数。早期单队列、链接模型及 Gate A–E 方案保存在[历史设计](learning-link-value-and-adaptive-frontier-design.md)中。模型效果仍需真实数据评估。

## Capture、Periodic 与 Frontend

内容只由 package 显式调用 SDK `archive`（含 `store_artifact`）保存。API、在线命令和 seed 必须经过 package，不能
绕过 package 写正文。manual GET/POST 与自动调度统一调用 `process_url(request)`。package 按站点规则处理并返回处理状态和归档引用。
普通网络获取本身不隐式创建 Capture。

唯一第一方 CaptureWriter 统一 request/response 规范化、identity、锁、Artifact 和 Capture 写入。
脚本通过 `archive.store(response, if_changed=False)` 保存已取得的响应；
`if_changed=True` 对相同 request identity 的规范化 bytes 与 metadata 比较后决定新增或复用。
HTTP 从发送到读完正文、browser 从导航到取得快照的实测耗时随响应传递，排除配额等待、初始化、后处理和入库；
纯合成内容网络耗时为零。Capture ID 使用抓取完成时刻，保留 10 ms 精度及碰撞递增带来的近似性。
默认 hooks 在 fetch 后立即归档原始响应，再后处理、解码和发现链接。归档、suppression 等数据库型 SDK 操作各自阶段提交，
后续异常只回滚未完成阶段。相关业务 SQL 与进度用 `db.transaction()` 原子提交；块内不放 HTTP/archive，不嵌套。
validation 业务事务整体回滚，activation prepare 与发布事实原子提交。失败回执在 SDK 返回前保存，本次已新建的 Capture 标记失败，
复用的历史成功不改写；每个失败尝试只累计相应 apex 一次。
selected canonical GET 的标准 fetch failure 必须在 package 回滚后仍独立保存；宿主使用 selection 冻结的 fetch 四字段
baseline 做 CAS，并与 processing failure 在独立短事务中原子结算，不能覆盖较新的 fetch 事实。
RunScope 保留受管理调用已确认的失败观察，宿主独立结算；调用中断不被猜测成 fetch failure。
正常返回时已提交的 fetch observation，以及 caught failure 后 deferred 的语义见[持久化合同](persistence-density-decisions.md#113-processingfetch-error-kind)。

replay 只读已保存 Capture/Artifact；package render 前验证 URL、Capture 与 graph 绑定，默认未命中不回源。
归档列表合并候选、排序及截页后，只验证实际展示条目的 Capture graph；落选候选及 lookahead 不触发当前页完整性失败。
replay、package render 的 payload 与控制台同地址，在沙箱 iframe（opaque origin）内运行，不能访问 operator API；
package static/action frontend 与 operator console 同源。

`crawl_plans` 由 package ID 拥有，apex 只是可选 context。调度使用内存 reservation，task 返回后独立执行
schedule version CAS；结算失败只释放 reservation，任务按至少一次再跑。`task_name` 是真实函数名，保留同包多个函数的独立周期。
`capture_requests` 的持久输入、等待、恢复和回执机制保持不变。frontend bytes 在 authoring 时构建并提交；activation 只物化已提交 bytes。
Frontend 仅保留 current 的物化文件，没有 release manifest/retention；URL revision 直接使用 Git commit OID。
Package 0 首次修复发布前使用 `deployment`，启动时替换其物化文件，静态响应禁用缓存；修复发布后使用 Git OID。非 current 静态资源返回 410、action 返回 409；
写操作失败或 outcome unknown 不自动重试。激活结果明确后回收非 current 文件；清理失败交给显式维护入口重试。

`apex_blacklist` 保留独立表，不合并到 `apex_domains.status`。2026-10-04 用户撤回此前合并决定；现有 `banned` 状态仍保留。
黑名单 API 按已有主域 ID 添加：先通过正常流程取消该主域的未完成生成任务，再将主域指向 package 0、清除等待绑定，
停用绑定该主域的定时任务；原包已无其他主域使用时也停用其定时任务。不会删除脚本、归档或修改共享包源码。
黑名单实时查询，添加后不需重启。发现链接的准入返回 false、sweep 跳过、显式 GET/POST 请求返回 skipped，
不发请求、不增加失败计数；已开始的调用可完成。宿主路由不再把黑名单主域的调用交给任何 package，其归档的 package render 返回 404。移除只解除黑名单，不恢复原脚本绑定、定时计划或已取消任务。
Discovery 首先判断网站是否涵盖主题内容或有助于发现相关页面；输出 `action`（create、reuse、wait、skip、blacklist）、
`package_id`（仅 reuse）、`apex_id`（仅 wait）和理由。每个决定的理由都写入 job.resolution，create/reuse 的理由同时交给
Authoring。充分证据表明整个主域无帮助时输出 blacklist：宿主结束该任务并加入黑名单，不生成候选。网络失败、单页无关和证据不足不能作为整域封禁依据。黑名单同时阻止人工/自动重新发起生成；须先解除。
这些确认来源及阶段见[第二轮精简决定](2026-09-24-second-simplification-audit-and-decisions.md#3-本轮用户决定)。

## 自动 Authoring 与共享笔记

自动 authoring 使用 apex 成功/失败计数，默认分数 `5 * success + failure` 和阈值 `50,200,500`。
阈值持久化为 PostgreSQL `INTEGER[]`，API 使用严格整数数组，`[]` 关闭阈值自动生成；界面可继续使用逗号分隔编辑。
计数事务在 apex 行锁下判断阈值，每次最多创建一个 job；已有未完成 job 时不重复创建。只有自动创建消耗 automatic count，
失败/reject 不返还；人工 job 不受自动次数限制。空阈值关闭自动创建，修改策略不全表扫描。

LLM 名额按严格优先级分配：运行故障修复（Package 0 最先）、已有候选的返修与人工修复、Discovery、新生成；同级按任务 ID。

Workflow 状态与含义见[发布流程](rollout.md#current-与工作流事实)。
AuthoringService 通过通用 LLMAdapter 工作，SceneExecutor 在每次 provider 调用前读取已保存的 profiles 和场景策略。
LLM agent 就是本机 CLI：每个 turn 构造 argv，直接运行 `codex exec` 或 `claude --print`，Prompt 从 stdin 传入。
两者使用各自本机 auth 与 settings，只附加 model、effort、输出 schema、事件格式和续接 session 等必要参数；
Codex 另附模型 shell 的代理排除设置。不设工具调用或 token 上限，每个 turn 只有墙钟超时。
`AICHIVER_SITE_AI_LLM_ADAPTER/MODEL/EFFORT` 提供初始化默认值，实际调用使用数据库保存的完整执行策略。
业务层提供 schema，CLI adapter 负责协议解析，共用进程管理和结果校验。恢复以宿主 checkpoint 为唯一依据；
重启后 adapter/model/effort 改变时保留候选代码、任务 Prompt 和剩余时间，在新 CLI 会话继续，不跨 provider 传 session ID。

生成与修复的规则正文按来源分工：prompt 写角色、访问边界、交付格式与终止合同，设计原则写设计与验收偏好，quickstart
写步骤、命令与示例，`--api` 写接口及运行语义；模型输入不含编写指南与 Runtime 合同。确实续接同一 provider 会话时只发送场景说明、终止合同和
TARGET CONTEXT，新会话总是收到完整 prompt。非 Package 0 候选根目录必须有固定小节的 `SITE_NOTES.md`；submit 的理由写明改动、
验证与已知缺口。验证失败反馈包含错误类型、消息和限长的包内 traceback 帧；同一候选重复出现相同失败，或单回合超时，
任务失败并保留工作区供显式续接。
完整恢复上下文与实际发往适配器的请求分开保存，记录格式见[请求审计](rollout.md#prompt-与请求审计)。

创建或复用 package 的 submit 可在 `bind_apexes` 声明同一业务的其他注册域。宿主在提交时按当前归属生成计划并保存到
`llm_jobs.apex_bindings`，每项仅保存 `apex_domain_id` 与 `from_package_id`，域名在响应时从主域表投影。
新域名在规划时独立登记为默认 Package 0 身份，Reject/Cancel 不删除该身份，路由迁移仍只在 activation 原子提交。
规范化后重复、本 job 自己的 apex 和已经属于目标包的项忽略，
黑名单、有进行中生成任务或所在包有未完成 writer 的主域退回模型。activation 在同一事务中逐项核对：
归属未变的绑定到本包，同时结束该主域排队或等待中的 Discovery；已变化的项跳过并记入 resolution。从其他生成包迁移主域只能经人工审核，
迁出的包停用该主域的定时任务，不再绑定任何主域时一并停用包级定时任务；其业务表数据不迁移也不删除。

正式 GLOBAL_NOTES 是唯一共享文件，无应用层大小上限、SHA、manifest 或版本历史，并且不进入 package source。
默认 AUTO 在 LLM turn 后直接替换，不等待 validation 或 package review；MANUAL 只提供独立文本 diff 和 approve/reject。
复杂的跨轮实验分析不得进入生产 authoring。

## 主线三实验约束

Generator 使用正式数据库完整 SQL、原 packfile、focused source/SDK/docs、普通 candidate、shell/Python、direct network、
Web Search 和显式 Authoring proxy route。provider transport 不成为模型 shell 的默认站点代理。归档正文不通过
JSON/base64 或逐 Artifact 临时文件搬运，模型按 locator 流式读取 packfile。
实验在保证生成质量满足要求的前提下，以减少工具调用和 token 为优化目标；它们是评价指标，实验与正式运行都不设上限。

clean room 只排除前轮 candidate、输出、报告、失败分析和站点特异答案；当前通用源码、文档及共享 baseline 可以可见。
单站 evaluator 只评价该实验，不能定义生产通用 semantic oracle。基础设施失败与模型质量分开记录，允许 Discovery
选择 none/skip。

当前实验矩阵保留为：

| 模型 | effort |
|---|---|
| `gpt-6-luna` | `xhigh`、`max` |
| `gpt-6.1-sol` | `xhigh`、`max`、`ultra` |

Luna 不使用 ultra，实验起点为 Luna/max。同一 round 在入口冻结模型、effort、Prompt、代码、数据与 notes baseline；
下一 round 才更改。实验完成、项目正式上线前，依据真实质量、稳定性、时延与成本选择产品默认，当前代码默认不构成产品决定。

实验 Generator 只编辑 round-local GLOBAL_NOTES；每轮结束后由**实验对话控制 LLM**读取本轮最终笔记，对比初始值，
依据完整证据记录并剔除不泛化内容、保留合格新增经验，将审核后的完整笔记写回源码作为下一轮唯一共享 baseline。当前实验不经过人工笔记审核、显式 promotion 或 package Accept 联动；原始 round notes 不自动继承，
Owner 可直接覆盖控制 LLM 的判断。控制器只位于 `local_experiments/`，站点坐标、candidate 答案、评价结果、模型排名和
轮次叙事不得进入共享笔记。

真实全流程实验的 GLOBAL_NOTES 从源码 `scripts/site_packages/knowledge/global-notes.md` 的最新审核版初始化，
与本轮其他启动输入一起冻结，轮内允许变化；不能因清空运行数据而写成空文件，也不能每轮恢复固定历史版本。
轮末读取最终笔记、对比本轮初始值并审核整份内容，同时评估 prompt 是否站点无关、可跨站点并泛化到其他错误：
提炼宽泛而可执行的判断原则，不能针对已出现的单一错误堆砌细节修补。
不符合要求的语句在实验目录记录原文和理由后从审核版删除，合格的新增经验保留；原始轮末文件、差异和审核依据单独归档。
先判断问题应由笔记、prompt、工具、流程或宿主代码解决。审核后的完整笔记写回上述源码文件，作为下一轮初始值；原始轮内笔记不未经审核直接继承。

适配器与测试通过不能替代真实模型端到端证据；当前缺口见[现状与债务](current-state-and-architecture-debt.md)。
