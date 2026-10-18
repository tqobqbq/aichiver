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

浏览器扩展、WARC/WACZ、统一 record backend、编号 crawler、逐 trial 历史、通用页面正文去重和旧 generated-script
控制面不属于当前产品。

- PostgreSQL 18 与 `migrations/versions/0001_fresh_schema.py` 是唯一数据库基线。ORM metadata 是 schema 单一来源，
  迁移与测试共用 `db/schema.py:create_schema`：`create_all` 加版本检查和 ProjectSecond 函数 SQL。
  平台数据库由当前代码创建，修改 schema 后重建，创建后不随意改动平台定义。不保留生产侧完整 schema 漂移审计或自动修复；
  建库正确性由建库和数据库行为测试验证，数据库真实约束及必要版本检查继续保留。
- 平台时间事实使用 ProjectSecond INTEGER，epoch 为 `2026-08-01T00:00:00Z`。
- GET/POST Capture 是两个 namespace，跨层传递 `CaptureRef(kind, id)`；浏览器 JSON 的 ID 使用 canonical 十进制字符串。
- Artifact ID 是永久 physical locator `(file_id << 40) | offset`；bootstrap 建立 ArtifactFile 0、空 Artifact 0 和 NUL 开头的 packfile 0。
- URL 使用 `canonical_wire_url`，fragment 不持久化。`path_digest` 是完整 canonical request target UTF-8 bytes 的 XXH3-128；
  命中后仍比较完整 path，碰撞时拒绝混淆身份。
- `get_urls` 保存冷 identity，一对一 `get_url_states` 保存 score、suppression、processing 和已提交 standard-fetch facts。
- 正确性所需 PK/UNIQUE、必要 FK、CAS、codebook 和 Capture graph verifier 不得被进程缓存或无锁的先查后写替代；
  在数据库行锁或 advisory lock 下串行化的读后写可以承担互斥（见[持久化原则](persistence-principles.md#约束边界)）。

## 应用与可信 Package

一个 deployment 只有一个单 worker `serve` 应用进程取得 coordinator leadership，拥有 AppResources、resident coordinator
和唯一 PackageRuntime。HTTP API、workflow、frontier、periodic 共用它；在线 CLI 只请求窄 operator HTTP API，
不暴露任意函数反射或通用 Runtime HTTP 接口。

提交前 `--validate` 目前保留短命独立 Runtime 和宿主资源，由 authoring turn 的进程树统一回收；不启动第二个 coordinator
或 Learning owner。它检查可继续编辑的候选目录，不替代提交后的 exact-commit validation。是否统一到 serve 属于需比较请求桥接、
锁、取消及环境差异后验证的架构调整，不作为可直接删除项，见[第六轮方案](2026-10-16-sixth-simplification-plan.md)。

主流程保留运行监督、共享资源、一致性、必要调度结算和发布；抓取、解析、发现、归档、periodic/frontend 业务尽量由
package 编排。每个 package 至多一个常驻脚本进程（Cell），从预热的模板进程 fork，加载 exact revision 后按 FIFO
一次执行一个调用；不同 package 并行。Cell 总数超过软目标时按 LRU 退役空闲 Cell，忙的 Cell 不退役；此外只在取消/超时、
崩溃、drain、revision 变化和关闭时结束。AppResources 唯一持有 Engine/session factory、HTTP transport/连接池、
browser 管理器、Artifact storage 和 Learning 模型；Session、根事务、cookie、browser context、scratch 和 cancellation
属于每次调用。

宿主以 `register("name")` 注册接口，统一 SDK 以 `f = expose("name")` 声明代理；导入不通信，Cell 绑定进程的 client，
每次调用绑定调用令牌，宿主只接受当前调用的请求。package 没有 `ctx`：入口只收关键字业务参数，宿主能力全部是自动作用于
当前调用的 SDK 模块函数，`site_package_sdk.current` 提供本次调用的 scratch/resources/deadline。
每条 Pipe 使用单次 pickle 编码及 `send_bytes/recv_bytes`，一个同步调用栈；固定 admission callback 一次带整批 URL，
可在栈内继续调用 SDK，不并发多路复用，不同 Cell 的连接并发处理。模块全局变量会在同一 Cell 的调用之间存活，
只能作为删除后不影响结果的缓存。
本轮不使用共享内存，不生成 `.pyi`；接口签名与说明服务于模型文档。纯计算保留在脚本侧。
详细决定及实施清单见[常驻脚本进程与无 ctx SDK](2026-10-07-resident-cell-runtime-design.md)。

package 是完全可信应用代码，可取得应用 DSN，导入标准库、第三方和 `aichiver.*`，访问网络、文件并创建额外连接或进程。
通过 prompt 要求脚本使用 SDK，不新增权限或安全校验。SDK 是易用接口；`db` 绑定宿主本次根事务但不构成权限限制。
进程边界用于执行与清理，不保证秘密、网络或文件隔离。绕过 SDK 的效果不纳入受管理资源的清理保证。
生成的在线 package 代码不得调用 LLM。

生成脚本及生成过程中的工具调用不得删除、重命名或修改主项目创建的表结构，包括列、约束、索引及其所属序列；
可管理 package 自建业务表。受保护表名由代码根据 ORM metadata 与迁移表生成并注入现有 prompt，不维护手写表名清单，
不增加 SQL 拦截或运行时 schema 巡检。数据访问仍遵循现有 SDK 与事务合同。

固定入口为：

| 文件 | 合同 |
|---|---|
| `router.py` | 同步 `select(url, function_name, kwargs)`，在 Cell 内选择对象并执行 |
| `lifecycle.py` | 同步 `prepare()`、`trial()`，返回 `None` |
| `frontend.py`，可选 | 调用指定的公开模块函数 |
| `periodic.py`，可选 | 调用 plan 指定的公开模块函数；绑定 apex 的 plan 传入 `apex_id` |
| `frontend.json`，可选 | 解析 `name/static_root` 字符串，缺失即不注册 frontend |

router 在 Cell 启动时真实导入，需要的可选模块首次使用时导入。validation 对 exact source 真实 import 全部存在的固定入口，
执行 lifecycle；未被入口 import 的文件不另建检查清单。SDK 只有 `site_package_sdk` 一个稳定公共命名空间，
按需导入，保留默认 hooks、HTML/JSON/text、Learning 和 Template Tree；不提供 package 模板系列。

## 事务、source 与更新

所有 live 正常返回均 COMMIT，包括 completed/skipped/deferred 和 render；异常 ROLLBACK。返回值须能在宿主 pickle 解码
（builtin 与 SDK 值），在 COMMIT 前完整传回；不设类型白名单。业务调用处直接消费结果，再用自己的事务结算 processing/schedule。

package 提交与宿主后续结算之间允许崩溃，系统接受至少一次执行。package 使用站点原生 identity、唯一约束和幂等写法；
不建立通用 operation ledger。COMMIT acknowledgement 不确定不能当作零副作用；网络、文件、sequence、subprocess、
额外连接及持久 `current.resources()` 不随标准根事务回滚。

Package 0 属于主项目 deployment，revision 固定为 `deployment`，不配置或计算源码摘要。非零 source 使用共享 bare `packages.git`；数据库
`site_ai_packages.current_commit_oid` 是 current source 唯一事实。candidate、review、activation 绑定 exact commit，
Git refs 只维持对象可达性，commit export 可由 Git 重建。Frontend bytes 在发布时物化；当前请求路径不自动重建丢失文件，
只保留 current 文件，包括更新期间 inactive 的原 current，见[发布流程](rollout.md)。

validation 在一次性 Cell 执行 `prepare → trial → ROLLBACK`。人工接受后，activation 对 exact reviewed commit 执行
`prepare`，并与 current source、package/apex/job、frontend 和 prepare 注册的 periodic facts 同一 COMMIT。

已有 package 的 authoring/update、activation 和删除共用 `runtime.drain(package_id)`：拒绝新调用，等待该 package 已接受的
全部调用完成与清理，退役其 Cell，并保持 blocked。authoring 前持久化 inactive；reject/cancel 恢复旧 current，activation 切换新 current，
退出 drain 后新调用才加载数据库指定的 current。停止排队中的调用直接移出队列；停止运行中的调用独立于普通 RPC，
拒绝其新操作并取消受管理调用，终止该 Cell 的进程树；回滚未提交事务及清理完成后才报告停止，不影响其他 package。
提交与取消有明确先后裁决，已经完成的效果保留。

删除同步检查非 Package 0、无 current/pending apex、enabled plan 或 unfinished job 引用；提交数据库删除后再清理
refs、缓存和 resources。清理失败不恢复已删除 package，平台不猜测删除其自建业务表。

## URL、Frontier 与 Learning

ID scanner 始终遍历 GET URL 表；队列只有一个 deque，ID 右入、已提交的 fast URL 左入、统一左出。
同 URL 不同时 queued/in-flight。adaptive sweep 保留 fixed tail、threshold、结构化 `urgency_policy_state` 和 cursor，低 urgency
仅跳过当前轮。内存队列、fast evidence 丢失不丢失持久 URL。

URL 只有通过目标 package 的 exact `True` admission 才可写入 frontier，未知 apex 先使用 Package 0。
admission 按目标 package 批量：同 package 一次回调到本 Cell，跨 package 每个目标一次调用；目标事务与源调用事务独立。
FIFO 下两个 package 的嵌套调用可能互相等待到 deadline，当前只记录不处理。
默认 HTML discovery 批量完成去重、admission、预测、普通准入和至多一次 fast 选择，assets 使用独立评分路径。

fast selection 要求 `0 <= fast_feedback_probability < 1`，先独立抽样，再按 history priority 或均匀探索选择。
不增加第二条 lane、burst 公平机制或确定性的有限等待保证。前插和学习反馈只在 package COMMIT 明确成功后发布。
Fast feedback 是所有模式共用的抓取路径，不随 Learning/training 开关关闭，也不为此增加模式判断。
开启训练时，快速抓取目标页取得结果 Y，与内存中的输入特征 X 配对，缩短 X 等待结果的时间；关闭训练时仍执行 fast 抓取，
但不因此训练模型。fast 选择与前插不依赖模型预测是否可用；学习证据单独保留并消费。

页面直接价值、HTML link direct、一跳 expansion 和 asset scorer 分开；一跳只使用直接子页面价值，不递归使用 child
expansion。应用进程唯一拥有可变模型和 checkpoint writer，SDK `learning` 经 Cell 的 Pipe 只读预测及查询 lineage。
Template Tree 的 HTML 归纳、抽取、render 和 drift 检查继续保留。

页面、链接直接头输出强相关／弱相关／无关，相关概率是前两项之和。一跳发现价值独立预测。
模型、ICU 领域词表与局部词关联仅消费 fast-feedback 流；不保存训练正文或特征集合，不启动回放重训。
默认以有界后台队列抽样 LLM，稳定后降低密度，保留随机抽查、未知特征、分歧与漂移补充。
独立标签训练页面基础模型，未标注页面的基础概率可低权重训练入链视图和词关联；软证据不增加独立校准支持。
新有效人工或 LLM 标签按 URL 覆盖当前标签，LLM confidence 只作为样本权重；自动词不改写 LLM 的主题定义。
达到统计门槛的领域词自动启用，人工可 pin/veto/clear。当前标签纠正是新的在线事件，不追溯撤销全部旧梯度。
具体容量、状态与验收边界见[纯流式协同学习方案](2026-10-17-streaming-learning-and-lexicon.md)。

[Learning policy](../config/topic-learning-policy.json) 当前为 `mode: disabled`，不启用模型准入或训练。
用户在 2026-10-04 确认按 Gate 分阶段开放：A→shadow、B→training、C→admission、D→active、E→expansion_active。
每阶段须通过对应及前序 Gate，并取得其所需的真实评估与运行证据；后续 Gate 未完成不阻止已通过阶段开放。
具体检查见[Learning 执行方案](learning-link-value-and-adaptive-frontier-execution-plan.md#8-gate-ae)。当前尚无通过证据，
配置继续 disabled；确认分阶段规则不等于已有 Gate 通过，也不改变所有模式共用 fast feedback 的要求。

## Capture、Periodic 与 Frontend

内容只由 package 显式调用 SDK `archive`（含 `store_artifact`）保存。API、在线命令和 seed 必须经过 package，不能
绕过 package 写正文。默认 manual GET/POST 调用 `capture_url`，package 可以调整保存行为或不保存。
普通网络获取本身不隐式创建 Capture。

唯一第一方 CaptureWriter 统一 request/response 规范化、identity、锁、Artifact 和 Capture 写入。
脚本通过 `archive.store(response, if_changed=False)` 保存已取得的响应；
`if_changed=True` 对相同 request identity 的规范化 bytes 与 metadata 比较后决定新增或复用。
HTTP 从发送到读完正文、browser 从导航到取得快照的实测耗时随响应传递，排除配额等待、初始化、后处理和入库；
纯合成内容网络耗时为零。Capture ID 使用抓取完成时刻，保留 10 ms 精度及碰撞递增带来的近似性。
默认 hooks 复用同一归档实现，仍可在归档前处理响应或移除归档步骤。suppression 写入本次 package 根事务，异常随之回滚。
selected canonical GET 的标准 fetch failure 必须在 package 回滚后仍独立保存；宿主使用 selection 冻结的 fetch 四字段
baseline 做 CAS，并与 processing failure 在独立短事务中原子结算，不能覆盖较新的 fetch 事实。
RunScope 保留受管理调用已确认的失败观察，宿主独立结算；调用中断不被猜测成 fetch failure。
正常返回时已提交的 fetch observation，以及 caught failure 后 deferred 的语义见[持久化合同](persistence-density-decisions.md#113-processingfetch-error-kind)。

replay 只读已保存 Capture/Artifact；package render 前验证 URL、Capture 与 graph 绑定，默认未命中不回源。
归档列表合并候选、排序及截页后，只验证实际展示条目的 Capture graph；落选候选及 lookahead 不触发当前页完整性失败。
replay、package render 使用独立 origin，不挂载 operator API；package static/action frontend 与 operator console 同源。

`crawl_plans` 由 package ID 拥有，apex 只是可选 context。调度使用内存 reservation，task 返回后独立执行
schedule version CAS；结算失败只释放 reservation，任务按至少一次再跑。frontend bytes 在 authoring 时构建并提交；activation 只物化已提交 bytes。
Frontend 仅保留 current 的物化文件，没有 release manifest/retention；URL revision 直接使用 Git commit OID。
Package 0 使用 `deployment`，启动时替换其物化文件，静态响应禁用缓存。非 current 静态资源返回 410、action 返回 409；
写操作失败或 outcome unknown 不自动重试。激活结果明确后回收非 current 文件；清理失败交给显式维护入口重试。

`apex_blacklist` 保留独立表，不合并到 `apex_domains.status`。2026-10-04 用户撤回此前合并决定；现有 `banned` 状态仍保留。
这些确认来源及阶段见[第二轮精简决定](2026-09-24-second-simplification-audit-and-decisions.md#3-本轮用户决定)。

## 自动 Authoring 与共享笔记

自动 authoring 使用 apex 成功/失败计数，默认分数 `5 * success + failure` 和阈值 `50,200,500`。
计数事务在 apex 行锁下判断阈值，每次最多创建一个 job；已有未完成 job 时不重复创建。只有自动创建消耗 automatic count，
失败/reject 不返还；人工 job 不受自动次数限制。空阈值关闭自动创建，修改策略不全表扫描。

Workflow 状态只有 queued、generating、validating、awaiting_review、publishing、succeeded、failed、cancelled、rejected。
AuthoringService 通过通用 LLMAdapter 工作，adapter/model/effort 在服务启动时固定，修改后重启 serve 生效。
LLM agent 就是本机 CLI：每个 turn 构造 argv，直接运行 `codex exec` 或 `claude --print`，Prompt 从 stdin 传入。
两者使用各自本机 auth 与 settings，只附加 model、effort、输出 schema、事件格式和续接 session 等必要参数；
Codex 另附模型 shell 的代理排除设置。不设工具调用或 token 上限，每个 turn 只有墙钟超时。
统一配置为 `AICHIVER_SITE_AI_LLM_ADAPTER/MODEL/EFFORT`；默认 Codex/Luna/max，Claude 必须显式填写 model 和 effort。
业务层提供 schema，CLI adapter 负责协议解析，共用进程管理和结果校验。恢复以宿主 checkpoint 为唯一依据；
重启后 adapter/model/effort 改变时保留候选代码、任务 Prompt 和剩余时间，在新 CLI 会话继续，不跨 provider 传 session ID。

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

实验 Generator 只编辑 round-local GLOBAL_NOTES；每轮结束后由**实验对话控制 LLM**依据完整证据去噪、泛化并重写下一轮
唯一共享 baseline。当前实验不经过人工笔记审核、显式 promotion 或 package Accept 联动；原始 round notes 不自动继承，
Owner 可直接覆盖控制 LLM 的判断。控制器只位于 `local_experiments/`，站点坐标、candidate 答案、评价结果、模型排名和
轮次叙事不得进入共享笔记。

适配器与测试通过不能替代真实模型端到端证据；当前缺口见[现状与债务](current-state-and-architecture-debt.md)。
