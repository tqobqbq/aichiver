# 当前状态与架构债务

2026-11-21 核对。现行 Frontier 按 rank 首抓、按 ID 与 urgency 复抓；宿主页面模型与标签采样使用[当前策略](../config/topic-learning-policy.json)。运行行为见 [G2](g2-topic-frontier-loop.md)和[Package Runtime](site-ai-package-runtime-contract.md)。以下旧轮次的测试、Gate 和实验结论仅描述当时的工作树。

## 已确认、待实现：2026-11-06 浏览器采集

用户已确认保存浏览器页面及资源响应、渲染后的页面和持续网络录制；接受浏览器已解压或已字符解码的响应表示。
沿用现有 Capture/Artifact 和按时间关联的整页回放，资源 URL 仅在回放时改写；不新增页面 Capture 分组、录制会话表、
独立网络观察层或全局回放顺序，不采集截图。

现有回放已经按身份与最近时间查找，子资源使用选中父 Capture 的时间。当前保存 API 仍执行服务端采集，尚无浏览器已取得
响应的导入入口；回放方法限于 GET/POST，WebSocket/EventSource 等被阻止。浏览器输入、编码适配、DOM 保存和特殊响应能力
均未实施或验证，不能把现有回放路径存在视为插件需求已经完成。

待定取舍、代码证据和阶段完成条件见[讨论记录](2026-11-06-browser-capture-decisions.md)与
[执行计划](2026-11-06-browser-capture-execution-plan.md)。本次仅新增文档，不改变数据库、运行配置或历史实验结论。

## 2026-11-03 Learning、Crawl 与 Runtime 核对（历史）

- 缺失或无效 learning policy 保留启动错误并降级为 disabled，不经第二个 loader 或隐藏默认值继续训练；
  ordinary frontier 使用非学习的 ID 扫描策略。`lexicon.json` 不兼容时记录错误、将原字节留在 `.rejected`，
  从 profile-only 词典继续，保留词项 API 与标注 provider；旧人工决定不迁移，sampling/model 恢复规则不变。
- Topic Review status 仅含启动 policy、四个 family 的已提交 checkpoint header 与数据库 sweep，删除实时 runtime 块；
  live readiness 仍可观察运行状态。SDK lineage 仅保留 decision policy 和词典快照，宿主每 operation 缓存，
  同步/异步请求均经过阶段检查；模型自身的预测合同、校准和真实锁边界仍保留。
- Review 每 URL 只有一条含 Capture ID 的当前标签；同 Capture 的人工判断阻止 LLM 覆盖，新 Capture 的 LLM 可替换旧 Capture 标签。
  被拒绝的 LLM 写入先回滚解锁，不改投影、不再构造独立训练观察。有效标签按当前 D/E1/discovery 重算调度分，可升可降；
  仅 abstain+unknown 是 no-op，Suppression 独立。词项响应保留全部人工 pin/veto，加有限 active-first 未决定项和 `candidate_total`，
  统计过期不隐藏人工决定，没有搜索或历史回填。
- 每 package 的写调用按 FIFO 获取执行位，process_url 在配置并发内执行，periodic/frontend action 等独占；
  render/admission/frontend.read 不进入写队列。普通 live 调用按 SDK 阶段提交，后续失败不能撤销已提交数据；
  lifecycle/validation 的外层原子事务及不确定 COMMIT 的业务事实恢复保持，不能表述为所有调用串行或整次调用统一回滚。
- Frontier 保留单 deque、fixed tail 与 selected GET fetch 的四字段 CAS；唯一 leader 在 dispatch 前 upsert/覆盖轮次状态，
  不恢复旧 round 的多字段 CAS 读回。关闭后台 crawl 时仍运行显式 Capture 的到期重试与 workflow，
  不运行 frontier/periodic 的后台驱动。Frontier/periodic 结算失败返回 `settlement_failed` 并释放 selection/reservation，
  不在同次调用读回或恢复阻塞，后续扫描/到期判断读取实际落库事实。显式请求的失败终态须随最终请求状态提交成功；
  `result.status=settlement_failed`、请求 state=failed，不是 `GetUrlErrorKind` 成员；遗留 running 恢复为 indeterminate，不自动重新执行。
- 黑名单由宿主路由、准入与调度处理，不再通过 SDK 暴露匹配接口。显式单 URL 保存按现行
  [G1 流程](g1-single-url-archive.md)与阶段提交语义运行，不提供另一套分析开关或独立归档执行模式。

本节是当前实现合同的核对，不新增测试通过总数，也不改变任何冻结实验、benchmark、F0 或 Gate A–E 结论。
最终验证仍须由源码静止后的独立执行记录证明；历史及相互重叠的定向回归不累加为当前全量通过数。

## 已实施：2026-10-28 生产与辅助层精简

按用户授权落实[本轮审计](2026-10-28-redundancy-and-workflow-audit.md)第 5–20 项：删除 RPC 失效兜底、无消费者状态、
Template Tree 全局唯一性统计和同义参数；Capture ID 共用 canonical parser；HTTP 直接携带分类并复用准入响应。
冻结词表直接进入内部匹配，Review 合并 latest Capture/graph 查询并删除重复过滤，标签保留入口验证和 CAS，精简中间检查与日志。
手动 Capture 使用完成回执，G2 投影复用已冻结事实；删除前端源码字符串伪测试，归档旧实验工具并只使用明确的候选路径。
当前文档引用 Runtime 并发、阶段事务与 Learning 模式的权威来源，不复制运行状态。

本轮没有 schema 变更，没有重建或修改应用数据库。第 1–4 项实验流程问题和需取舍的行为保持待处理；
具体边界与本轮验证记录见同一审计报告，历史实验结论不改写。

## 已实施：2026-10-22 精简

- Template Tree 删除逐字符无消费者位置表，复用 tokenize/属性解析和 record assertion 编译。
  Cell 结束直接唤醒等待 lane，删除每 lane 的 20 ms 空轮询；默认 GET transport failure 不再二次提交同一失败观察。
- disabled learning 不提取 HTML 链接文本/DOM 证据；启用时按预算取上下文，同一容器与 URL 解析复用。
  页面关键词只匹配一次，未变词典复用 snapshot，三个 HTML 模型头共享特征分组；统计持久化与各模型校准保持。
- 候选结构检查不再递归编译 `.py`，真实 import/lifecycle 验证检查实际导入路径。
  删除实验 provider probe 及启动阻断；正式调用失败仍正常记录。页面标注保留 direct/discovery 与 provenance，
  删除恒定 confidence、空 reason codes、摘录及展示权重；独立标签训练权重统一为 1，保留证据充分性和 Capture CAS。
- Workflow 每批 reconcile、每次审核共享 policy，真实模型调用仍刷新配置；代理 CLI 复用宿主解析器。
  实验只用字节与可执行位判定输入变化，时间戳与 Git HEAD 作为审计信息；初始数据直接归档，结果 watcher 只响应结果文件事件。
  源码归档和模型可见源码仍分别保存，承担不同隔离职责；历史冻结输入与验收结论不改写。
- 删除无消费者的 CLI 清洗器、时间/cursor helper、测试专用生产接口和重复域名状态枚举。
  域名状态修改直接返回写入回执；LLM 命令预览只接收影响命令的字段并防抖，名称和超时编辑不再重复请求。

本轮 schema 删除页面标签的 `confidence`、`reason_codes_json`，按项目规则在新数据库创建，不提供旧结构兼容。
验证：unit/contract 完整收集 3,264 项，首轮 3,261 通过；两项旧全树编译断言及一项缺失隔离 authoring sandbox
的 Runtime 所有权清单更新后，相关 12 项候选工具、7 项所有权/文档合同回归通过。
隔离 PostgreSQL 的 schema、authoring、learning 与 parallel RPC 集合 90 项中首轮 88 通过，旧 generator fixture
补齐既有 `record_submission` 接口后相关 5 项通过；另有事务/stage/failure 58 项和 URL behavior 28 项通过。
当前维护的实验工具 138 项通过（其中 2 项读取专用测试数据库配置后重跑）；frontend 81 项与生产构建通过。
各定向回归存在重叠，不累加为总数。

递归收集整个 `local_experiments/site_ai` 曾因历史冻结副本依赖旧接口产生 13 个 collection errors；这些文件不属于
当前 `testpaths`，本轮未适配或重跑历史验收。归档 r04 诊断的已知失效见
[既有记录](2026-10-21-host-call-authoring-and-prompt-decisions.md#测试)。
用户明确选择保留正在生成的 r06，暂不重建应用库。本轮未停止服务或改动其数据库；新 schema 已在隔离数据库验证，
新代码部署时仍须重建应用库，不对旧结构在线补改。
未调用真实 LLM 或进行负载压测，也未将局部机制测试视为真实 LLM 质量或整体吞吐证据。

## 已实施：追加审计的 18 项精简（2026-10-16）

按用户授权完成[代码与流程审计](2026-10-16-code-and-workflow-audit.md#18-项实施结果)的全部 18 项：
补齐域名列表先截页后验证，删除遗留 claim lease 与 frontend static root 列、无消费者 helper、死分支和结构快照；
精简模型更新、sealed evaluation、codec、origin 与 POST identity 的重复工作，改为流式汇总 authoring 输出，
复用不可变源码 revision 的分页数据，并避免 HEAD/304 读取正文。二进制 diff 已改为路径、变更类型和旧/新大小摘要。

提交前独立候选 `--validate`、提交后 exact-commit validation、activation prepare，以及真实完整性、并发和资源清理边界继续保留。
另已实现统一 `archive.store(response, if_changed=False)` 与真实网络计时；源码冷缓存、Package 0 和时间精度的限制见本文后续记录。

## 已实施：第六轮精简（2026-10-16）

按[第六轮方案](2026-10-16-sixth-simplification-plan.md)删除生产深度 schema 审计，平台定义由当前代码创建、变更后重建；
现有生成 prompt 自动注入主项目表名和结构保护规则。保留候选 `--validate` 的独立短命资源；资源统一需要另行比较并验证。
归档列表只验证展示页，并保留翻页后的完整性失败。Learning 审核共用同次 Capture 证据、反馈去掉无用预测；
G2 内部实验不重复训练自证，外部 artifact 仍重建核对。Authoring terminal、事件解析、默认 SDK、Template Tree 与 HTTP
删除重复工作。实际验证及有理由保留的边界见方案执行记录。

## 已实施：第五轮精简（2026-10-12）

按[第五轮审计](2026-10-11-fifth-simplification-audit.md)删除无消费者的 authoring 字段、asset 评分明细与参数，
精简内部结果验证与反射兜底；分词、模型特征解码、残差统计各复用本次输入的处理结果。
条件归档复用正文摘要，并在一条 SQL 中查询最新 Capture 及完整 graph；发布成功路径省去一次重复读回，
COMMIT 不确定时的加锁确认保留。审核 API 与 fast-feedback 当次证据读取复用应用注入的 storage；页面模型不再历史重建。
实际改动、对照测量、回归范围和保留项见[实施记录](2026-10-12-fifth-simplification-results.md)。
实验冻结输入工具的过时导入及测试接口也已修复，冻结输入、实验启动与相关服务回归 82 项通过。

## 已实施：第四轮精简（2026-10-10）

用户确认按[第四轮审计](2026-10-10-fourth-simplification-audit-and-decisions.md)全部实施：热路径修复、存储层收缩、
frontier/periodic 由唯一 leader 普通写入、删除 authoring claim lease、错误码与 Pipe 返回值白名单收缩。执行状态见该文第 5 节。
其中 claim lease 行为先前已删除，遗漏的 `claim_owner`、`claim_expires_at` ORM 列由 2026-10-16 追加审计实施时补删。

## 已实施：常驻 Cell 与无 ctx SDK

2026-10-07 用户确认并授权本轮重构，替代 10-04 的每 run 独立进程模型（记录保留在
[并行脚本与统一 RPC](2026-10-04-parallel-script-rpc-design.md)）。每个 package 至多一个常驻 Cell，绑定 exact revision；
宿主按 apex 路由到 package，Cell 内 `router.py` 再路由。每个 package 一条写调用 FIFO，空闲 Cell 按 LRU 软目标（默认 16）退役。
Cell 从预导入 runtime/SDK 并 `gc.freeze()` 的专用模板进程 fork，宿主持有 pidfd；package 字节码写入 `runtime/pycache`。

package 没有 ctx：入口只收关键字参数，宿主能力全部是作用于当前调用的 SDK 模块函数，调用 token 使已结束调用的请求被拒绝。
脚本可调用的宿主函数只有一张 `@register` 表；learning、HTTP quota、跨 package admission 由宿主内部直接调用。
discovery admission 按目标 package 批量。2026-10-21 起 render、admission 与 frontend.read 作为只读入口不进入 FIFO，
嵌套跨 package 调用不再互相等待，见[宿主调用与生成流程决定](2026-10-21-host-call-authoring-and-prompt-decisions.md)。
重资源仍只由宿主持有；事务、提交与停止语义不变，可信代码仍只通过 prompt 约定使用 SDK。

当前取消先协作通知调用并等待宿主操作收尾，无响应时再退役 Cell；具体边界见
[Runtime 合同](site-ai-package-runtime-contract.md#drain更新和取消)。
代码完成不等于性能或产品 Gate 通过；实施清单与本工作树统一验证结果记录在
[设计文档](2026-10-07-resident-cell-runtime-design.md#验证记录)。

## 已落地的结构

- 单 worker `serve` 的 AppResources 唯一拥有 leadership、resident coordinator、PackageRuntime、workflow、authoring 和 learning；
  在线 CLI 经 operator HTTP API，API routes 不创建第二个 Runtime；候选 `--validate` 与隔离 authoring sandbox 保留短命独立 Runtime/资源。
- live 按 SDK task 分配 Session 并允许阶段提交，validation 阶段仅 flush、最终回滚；activation 与发布事实原子提交；
  每 package 写调用 FIFO 与常驻 Cell、只读入口并行、空闲 LRU 软目标；取消按 run_id 定位一次调用，drain 退回未开始调用，
  等待已开始调用完成清理并退役 Cell。
- 发布 source 以数据库 current commit 为准，Git refs 保持可达。Package 0 首次修复发布前使用部署源码和 `deployment`，没有源码摘要。
- CaptureWriter 统一写入；manual GET/POST 和 seed 经 package，离线 replay 只读验证过的 Capture/Artifact。
- frontier 按 rank 首抓，复抓保留 fixed-tail adaptive sweep；apex 计数与自动 authoring 判断在同一短事务结算。
- Workflow 状态机中已有 package 的更新、activation 和同步删除共用 drain；路由状态由持久 job 阶段与 runtime_paused 派生，
  人工等待不持有数据库事务。普通更新的 reject/cancel 不解除运行故障暂停。
- Codex / Claude adapter 每 turn 分别直接运行本机 `codex exec` / `claude --print`，使用本机 auth/settings；
  每次 provider 调用前读取最新配置与场景策略，包括 fallback 尝试。两者共用进程管理、结构化结果校验和 checkpoint 恢复，页面标注复用相同调用接口。
  CLI 切换保留候选和任务并开启新会话；恢复不依赖 provider 原始事件或上一轮结果。
  不设工具调用或 token 上限，保留每 turn 墙钟超时及 cgroup 进程树清理。旧独立 CODEX_HOME、权限 profile、预算账本及 canary 已删除。
- 正式 GLOBAL_NOTES AUTO/MANUAL 独立于 package review；实验冻结输入与跨轮 notes 控制器只在 `local_experiments/site_ai/`。
- Term mining 使用 Unicode 原文候选与内存 StreamingLexicon，发布不可变词表快照并通过 checkpoint 持久化；不依赖 SQL SAVEPOINT 撤销内存更新。
  词项共享 255 codepoint/512 UTF-8 字节上限，Matcher 接受完整词库，输入上限 4096 项，每类最多输出 256 项命中证据。
- `apex_blacklist` 保留独立表，由宿主路由、admission 与调度统一读取；不再要求 Package 0 调用 SDK 匹配器。
  2026-10-04 用户撤回合并到 `apex_domains.status` 的决定，现有 `banned` 状态保留。

目录和所有权见[仓库结构](repository-structure.md)，事务与失败边界见[Runtime 合同](site-ai-package-runtime-contract.md)。
上述清单不重复各领域合同的完整规则。

## 最近已完成的精简

2026-10-16 的[第六轮方案与执行记录](2026-10-16-sixth-simplification-plan.md)涵盖平台表 prompt 保护、
保留独立候选 `--validate`、归档展示页验证，以及 Authoring/Learning/Template Tree/HTTP 的重复工作清理。

[第二轮审计第 5 节](2026-09-24-second-simplification-audit-and-decisions.md#5-执行阶段与状态)记录了阶段 1–5 和 10 月 4 日修订：

- 删除不可达 transport、无消费者的接口/计数器、训练样本导出及 LLM term 决策；保留公共 SDK、Learning 和 Template Tree。
- [纯流式学习](2026-10-17-streaming-learning-and-lexicon.md)替换原 SQL term mining 和页面样本重建：ICU、多语领域词、有界模型状态共同在线更新。
- 人工页面标注只提交 URL、capture 并发身份和 direct/discovery 两标签，来源元数据由服务端构造；当前有效标签按 URL 覆盖。
- AppResources 组装自动稀疏抽样 LLM 与人工入口，复用 authoring 配置；自动词不扩大 LLM 主题定义。
  机制测试不代表真实标签质量、召回改善或 Learning Gate 已验收。
- 持久文件操作已收缩为临时文件、fsync、rename 与父目录 fsync；2026-10-10 起不再使用文件锁、ready marker、不确定结果读回或发布树逐层 fingerprint 重验。
  Artifact 使用唯一 `LocalArtifactStorage`，byte API 直接传 packed ID 与长度；通用 Provider/Protocol、version_id 和字符串 locator 往返已删除。
- 每个 Learning family 一个原子替换的 checkpoint 文件；删除 generation/manifest，配置使用 `AICHIVER_LEARNING_CHECKPOINT_DIR`。
- 诊断收敛为在线 readiness 与离线 productization gate；无效 topic/learning 文件只降级相应能力。
  在线 CLI 只构造 ClientSettings，不受模型等无关配置错误阻断。
- sequence、FK/UNIQUE 与读回校验的现行边界见[持久化原则](persistence-principles.md#约束边界)；不再复制表数和约束数快照。
- schema、cursor、Learning、term mining、G2 benchmark 与 Package 0 的额外摘要已清理。
  批准的 Hash 例外仍以[需求](requirements-and-framework.md#最小机制与严格-hash-禁令)为准，已有代码不产生新授权。

## 第二轮结构与行为改造（历史）

- **Schema 单一来源：** ORM metadata 经 `db/schema.py:create_schema` 供迁移与测试共用。
  平台数据库由当前代码创建，修改 schema 后重建，创建后不随意改动定义。生产侧深度 schema 审计已删除；
  保留 revision readiness、显式重建、版本门、真实数据库约束与隔离数据库行为测试。
- **Frontend 仅 current：** 删除 release manifest、retention 与编码 token；URL 使用 Git OID，Package 0 首次修复发布前使用 `deployment`。
  旧 static 返回 410，旧 action 返回 409。发布结果确认后回收非 current 文件，COMMIT 不确定时先读回事实。
- **单一运行数据与入口：** source 统一使用 `RuntimeSnapshot`，repository 改为具体类；每次调用只构造一个 operation context。
  urgency facts/常量与 sweep callable 统一；此前固定 capability 分发由本轮统一 register/expose RPC 替代。
- **URL 与数据库边界：** URL/PSL/identity 投影统一在 `url_identity.py`；查找与创建归 `db/url_persistence.py`。
  GET/POST Capture 共用列定义；Content-Type codebook 不设进程缓存，在调用方事务内查找或 get-or-create。
- **重复代码：** 合并 Template Tree 的等价 helper、文件审核接口、Capture 页面验证、SAVEPOINT 结算、forkserver 和 worker 检查。
  不同数值语义、资源生命周期及外部输入校验仍保留在各自边界，避免为相似函数名再造通用层。
- **Learning 与失败事实：** fast feedback 在所有模式共用，训练开启时才消费 X/Y；lineage 每 operation 冻结。
  selected GET 的已确认 transport failure 在宿主独立以四字段 CAS 结算；普通异常与 processing failure 原子提交，
  deferred 只结算 fetch。并发新事实、同 operation 多次抓取以及不确定 COMMIT 由对应回归验证。

上述改造的最终测试结果集中记录在[第二轮审计 5.5](2026-09-24-second-simplification-audit-and-decisions.md#55-2026-10-04-按文档实施)。
Frontend 物化文件仍须随数据库和 Git 协调备份，非零 package 的请求路径不自动重建丢失文件，见[发布流程](rollout.md)。

## 早期 Learning 分阶段方案（历史）

2026-10 的链接模型、分阶段模式和 Gate A–E 属于[历史执行方案](learning-link-value-and-adaptive-frontier-execution-plan.md#8-gate-ae)。当前页面模型的运行状态由实际加载的策略、主题和编码器决定。

[fetch failure 独立保存与 CAS](persistence-density-decisions.md#113-processingfetch-error-kind)也已确认：
失败记录不能随 package 回滚丢失；本轮已按该合同修改执行路径。

## 验证记录与证据边界

2026-10-16 追加审计的实施结果与历史探针见[代码与流程审计](2026-10-16-code-and-workflow-audit.md#验证记录)。
该轮 unit/contract **2,756 项通过**（含完整 G2）；隔离 PostgreSQL **397 项已覆盖**，首轮 3 处旧测试经修正后相关 69 项重跑全部通过；
前端 **66 项通过**且生产构建通过，`git diff --check` 通过。审计阶段与各子任务的重叠定向测试不累加为总数。

2026-10-12 的精简回归与同机小样本测量见[第五轮实施记录](2026-10-12-fifth-simplification-results.md)；
函数耗时改善不等于产品 Gate、真实 LLM 质量或整体吞吐已验收。

前一轮精简的完整门记录见[第二轮审计 5.5](2026-09-24-second-simplification-audit-and-decisions.md#55-2026-10-04-按文档实施)。
2026-10-07 常驻 Cell 的实施及统一验证记录见[设计文档](2026-10-07-resident-cell-runtime-design.md#验证记录)；
2026-10-05 的[并行脚本记录](2026-10-04-parallel-script-rpc-design.md#验证记录)对应已被替代的每 run 进程模型，不与本轮数字累加。
此前 3,349 unit/contract、484 PostgreSQL integration 属于 5.3 的历史基线，不与本轮定向测试或全量测试累加。
更早的 Runtime、目录迁移、流式挖词及精简测量保留各自输入、环境和日期。

早期 native sandbox canary 只证明当时的 adapter；该机制已删除，不能用旧结果证明当前 CLI/provider 能力。
2026-10-16 该轮未触发真实付费模型或启用 Learning。fresh schema 已在隔离集成库验证；用户确认停止 Pixiv 实验后，
应用库 `webarchiver` 已清空重建并完成 bootstrap。三个无消费者列已移除，Capture/job 为空，仅有 active Package 0，
readiness 检查通过；服务保持停止。自动测试、真实模型质量与容量验证是不同证据。

Learning Frontier 测试会比较冻结前后的工作树源码；运行期间修改源码会报 `rollout_source_mismatch`，完整门应在源码静止时运行。
本机代理环境可能影响回环连接测试，integration 应按环境设置 `NO_PROXY=127.0.0.1,localhost`。

## 2026-10-16 追加精简的限制与未完成事项

源码正文分页已改成 stat/seek/有界读取，但第一次文本/二进制分类仍可能扫描完整文件。
2026-10-18 已将冷 diff 改为读取 exact Git commits 的变化 blobs，不再物化并遍历两棵源码树；Git archive 经临时文件流式解包，
避免完整 tar 驻留内存。二进制差异仍保留旧新大小与模式摘要。
文件列表、类型与 diff 的 LRU 分别以 32、256、8 项为上限，键包含文件系统路径与 Git OID；这是条目数上限，不是总字节上限，
并发冷缓存不保证只计算一次。Package 0 没有不可变 Git OID，绕过文件列表和类型缓存。
Authoring 不再保留完整 stdout/events，但 Claude 消息及工具去重状态仍随实际消息数量增长。

**已实施：真实网络计时与统一归档接口。** SDK `archive.store(response, if_changed=False)` 接受已取得的响应，
宿主通过唯一 CaptureWriter 完成 ID 分配与写入。HTTP 计首次发送到完整读完正文（含重定向），browser 计导航到取得快照；
排除配额等待、初始化、解析和入库。`FetchedResponse` 携带完成时刻与耗时，`with_content()` 保留它们；
纯合成响应使用构造时刻及零网络耗时，第三方抓取库需提供自己的测量值。
默认 hooks 的独立处理顺序保留，旧归档 API 已移除，动态 authoring 帮助同步新公开接口。
Capture ID 的完成时间为整秒，耗时为 10 ms ticks，低位仍可因同秒碰撞递增，因此 started_at 是近似值。

2026-10-18 用户确认后已删除源码二进制 base64 浏览，保留元信息；Accept 允许部分加载，明确显示尚未加载的内容，
保留原确认、错误提示和 exact commit/epoch 检查。源码分页只在新响应入口校验正文，不重新编码旧页。
候选 `--validate` 统一到 serve 仍须比较请求桥接、FIFO/锁、取消、环境差异与资源生命周期，本轮不删除独立短命资源。

本轮还删除生产 one-hop 的预测补齐残留、旧挖词解析器与内部重复自证，合并 HTML region 扫描、词候选输入准备、
Template Tree 重复认证和取消结算，减少稳定待审核轮询；disabled/shadow 不创建在线学习线程，词典启动只恢复一次，
checkpoint 统一现有持久文件原语。G2 内部模型快照直接构造分离容器并按类型比较，外部 artifact 核对与评估门保持。
逐项决定、保留边界与本轮验证见[2026-10-18 审查实施记录](2026-10-18-code-and-workflow-audit.md)。

## 尚未取得的产品与容量证据

- 当前页面模型的真实相关性、校准、分层首抓带来的召回变化、吞吐和标注成本仍待评估。
- 没有当前 Runtime 的付费真实 LLM 端到端验收。Discovery、Authoring、同 session repair、none/skip、review/activation 后执行、
  正式数据库直接 SQL 与跨轮通用 notes 都需真实可比实验。模型矩阵与实验起点见[需求](requirements-and-framework.md#主线三实验约束)，
  代码默认不等于产品默认。
- 2026-10-07 只有本机小样本的 runtime 自身开销（模板 fork、新 Cell 首次调用、热调用、SDK RPC 往返、Cell 私有内存，
  见[设计文档](2026-10-07-resident-cell-runtime-design.md#验证记录)）；旧 forkserver 驻留 Cell 的测量只对应旧结构。
  integration 覆盖调用间共享 HTTP 连接池与 quota、cookie 不共享，以及真实 PostgreSQL 操作取消后回滚并归还连接池；
  仍未测定代表性任务的端到端吞吐和 RSS，不能据此推导容量或内存上限。按用户要求不进行极限负载压测。
- 远端 provider/站点 browser 网络、deadline、进程清理，以及人工桌面/移动端使用效果。
- 超 shared buffers 数据规模的 PostgreSQL/TOAST/autovacuum/freeze/reindex、TB 级备份恢复；大表统计、frontier 查询和 console
  分页的 EXPLAIN/负载；真实 Git 仓库规模的维护耗时。
- 挖词在代表性语料上的新词/完整短语召回、审核噪声、背景频率及真实负载成本。本地有限输入测量不构成生产质量或吞吐证明。

仍有效的历史测量保留其输入、环境与日期；后续只用新证据更新对应结论，不把旧报告当作第二套运行合同。
