# 当前状态与架构债务

核对日期：2026-10-12。本文以当前工作树为实现基线；**代码存在、历史测试通过、当前验证通过和产品要求已完成是不同事实**。
产品要求见[需求与框架](requirements-and-framework.md)，当前精简工作与用户决定见
[第二轮审计](2026-09-24-second-simplification-audit-and-decisions.md)及
[常驻 Cell 运行时](2026-10-07-resident-cell-runtime-design.md)。旧 Runtime 重构完成不代表后续阶段已完成。

## 已实施：第五轮精简（2026-10-12）

按[第五轮审计](2026-10-11-fifth-simplification-audit.md)删除无消费者的 authoring 字段、asset 评分明细与参数，
精简内部结果验证与反射兜底；分词、模型特征解码、残差统计各复用本次输入的处理结果。
条件归档复用正文摘要，并在一条 SQL 中查询最新 Capture 及完整 graph；发布成功路径省去一次重复读回，
COMMIT 不确定时的加锁确认保留。审核 API 与模型重建复用应用注入的 storage。
实际改动、对照测量、回归范围和保留项见[实施记录](2026-10-12-fifth-simplification-results.md)。
实验冻结输入工具的过时导入及测试接口也已修复，冻结输入、实验启动与相关服务回归 82 项通过。

## 已实施：第四轮精简（2026-10-10）

用户确认按[第四轮审计](2026-10-10-fourth-simplification-audit-and-decisions.md)全部实施：热路径修复、存储层收缩、
frontier/periodic 由唯一 leader 普通写入、删除 authoring claim lease、错误码与 Pipe 返回值白名单收缩。执行状态见该文第 5 节。

## 已实施：常驻 Cell 与无 ctx SDK

2026-10-07 用户确认并授权本轮重构，替代 10-04 的每 run 独立进程模型（记录保留在
[并行脚本与统一 RPC](2026-10-04-parallel-script-rpc-design.md)）。每个 package 至多一个常驻 Cell，绑定 exact revision；
宿主按 apex 路由到 package，Cell 内 `router.py` 再路由。每个 package 一条 FIFO，空闲 Cell 按 LRU 软目标（默认 16）退役。
Cell 从预导入 runtime/SDK 并 `gc.freeze()` 的专用模板进程 fork，宿主持有 pidfd；package 字节码写入 `runtime/pycache`。

package 没有 ctx：入口只收关键字参数，宿主能力全部是作用于当前调用的 SDK 模块函数，调用 token 使已结束调用的请求被拒绝。
脚本可调用的宿主函数只有一张 `@register` 表；learning、HTTP quota、跨 package admission 由宿主内部直接调用。
discovery admission 按目标 package 批量。嵌套跨 package 调用在 FIFO 下的相互等待只在文档说明，不增加代码。
重资源仍只由宿主持有；事务、提交与停止语义不变，可信代码仍只通过 prompt 约定使用 SDK。

取消立即开始 Cell 终止与宿主操作收尾；PostgreSQL/browser 可主动取消，同步 HTTP 等当前有界 I/O 结束后才能完成清理。
代码完成不等于性能或产品 Gate 通过；实施清单与本工作树统一验证结果记录在
[设计文档](2026-10-07-resident-cell-runtime-design.md#验证记录)。

## 已落地的结构

- 单 worker `serve` 的 AppResources 唯一拥有 leadership、resident coordinator、PackageRuntime、workflow、authoring 和 learning；
  在线 CLI 经 operator HTTP API，API routes 不创建第二个 Runtime。
- 事务语义保留 live 正常返回提交、validation 回滚、activation 与发布事实原子提交；
  每 package FIFO 与常驻 Cell、空闲 LRU 软目标；取消按 run_id 定位一次调用，drain 等待该 package 已接受调用（含排队）
  全部清理并退役 Cell。
- 非零 source 以数据库 current commit 为准，Git refs 保持可达。Package 0 随应用发布，revision 固定为 `deployment`，没有源码摘要。
- CaptureWriter 统一写入；manual GET/POST 和 seed 经 package，离线 replay 只读验证过的 Capture/Artifact。
- frontier 为单 deque，ID 右入、fast 左入；fixed-tail adaptive sweep 保留。apex 计数与自动 authoring 判断在同一短事务结算。
- Workflow 使用九状态，已有 package 的更新、activation 和同步删除共用 drain 与持久 inactive；人工等待不持有数据库事务。
- Codex / Claude adapter 每 turn 分别直接运行本机 `codex exec` / `claude --print`，使用本机 auth/settings；
  adapter/model/effort 在启动时固定。两者共用进程管理、结构化结果校验和 checkpoint 恢复，页面标注复用相同调用接口。
  CLI 切换保留候选和任务并开启新会话；恢复不依赖 provider 原始事件或上一轮结果。
  不设工具调用或 token 上限，保留每 turn 墙钟超时及 cgroup 进程树清理。旧独立 CODEX_HOME、权限 profile、预算账本及 canary 已删除。
- 正式 GLOBAL_NOTES AUTO/MANUAL 独立于 package review；实验冻结输入与跨轮 notes 控制器只在 `local_experiments/site_ai/`。
- Term mining 使用固定 Unicode 原文候选、词级衰减统计、最新人工决定与根事务原子结算；SAVEPOINT 回滚撤销相应增量。
  词项共享 255 codepoint/512 UTF-8 字节上限，Matcher 接受完整词库，输入上限 4096 项，每类最多输出 256 项命中证据。
- `apex_blacklist` 保留独立表，Package 0 继续读取它；2026-10-04 用户撤回合并到 `apex_domains.status` 的决定，现有 `banned` 状态保留。

目录和所有权见[仓库结构](repository-structure.md)，事务与失败边界见[Runtime 合同](site-ai-package-runtime-contract.md)。
上述清单不重复各领域合同的完整规则。

## 最近已完成的精简

[第二轮审计第 5 节](2026-09-24-second-simplification-audit-and-decisions.md#5-执行阶段与状态)记录了阶段 1–5 和 10 月 4 日修订：

- 删除不可达 transport、无消费者的接口/计数器、训练样本导出及 LLM term 决策；保留公共 SDK、Learning 和 Template Tree。
- term 审核提交后刷新父进程唯一 matcher；不确定 COMMIT 后在同一 advisory lock 下新连接读回，再发布实际词表。
  脚本通过父进程读取 vocabulary，不再逐 Capture 解析 profile/查询批准词。
- 人工页面标注只提交 URL、capture 并发身份和 label，其余元数据由服务端构造；term 最新审核时间存入 `reviewed_at` 列。
- AppResources 已组装 LLM 页面 provider；通用 LLMAdapter 的一次性结构化调用复用启动时的 authoring 配置，
  审核页手动触发批次并显式继续游标。fake adapter 测试覆盖写入、样本权重与 capture CAS，真实模型标签质量仍未验收。
- 持久文件操作已收缩为临时文件、fsync、rename 与父目录 fsync；2026-10-10 起不再使用文件锁、ready marker、不确定结果读回或发布树逐层 fingerprint 重验。
  Artifact 使用唯一 `LocalArtifactStorage`，byte API 直接传 packed ID 与长度；通用 Provider/Protocol、version_id 和字符串 locator 往返已删除。
- 每个 Learning family 一个原子替换的 checkpoint 文件；删除 generation/manifest，配置使用 `AICHIVER_LEARNING_CHECKPOINT_DIR`。
- 诊断收敛为在线 readiness 与离线 productization gate；无效 topic/learning 文件只降级相应能力。
  在线 CLI 只构造 ClientSettings，不受模型等无关配置错误阻断。
- sequence、FK/UNIQUE 与读回校验的现行边界见[持久化原则](persistence-principles.md#约束边界)；不再复制表数和约束数快照。
- schema、cursor、Learning、term mining、G2 benchmark 与 Package 0 的额外摘要已清理。
  批准的 Hash 例外仍以[需求](requirements-and-framework.md#最小机制与严格-hash-禁令)为准，已有代码不产生新授权。

## 本轮结构与行为改造

- **Schema 单一来源：** ORM metadata 经 `db/schema.py:create_schema` 供迁移与测试共用。
  常规漂移采用 Alembic 比较；保留 PostgreSQL 的列/PK 顺序、默认值文本、函数、索引选项/有效性、约束生效、owner 与序列检查。
  删除重复手写 DDL、metadata 签名及无人使用的 `aichiver_control` schema。
- **Frontend 仅 current：** 删除 release manifest、retention 与编码 token；URL 使用 Git OID，Package 0 使用 `deployment`。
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

## 已确认的分阶段启用规则

用户在 2026-10-04 确认 Learning 分阶段开放：先通过 A 开放旁观预测（shadow），再按 B/C/D/E 逐步开放
训练、链接准入、扫描调度和一跳探索价值。每阶段须通过对应及前序 Gate；不要求后续阶段先验收完成。
具体证据要求见[Learning 执行方案](learning-link-value-and-adaptive-frontier-execution-plan.md#8-gate-ae)。

当前真实评估尚未完成，配置继续 disabled。分阶段规则已确定，但不构成 Gate 已通过的证据。
fast feedback 仍是各模式共同的抓取路径，开启训练时才消费相应 X/Y 样本。

[fetch failure 独立保存与 CAS](persistence-density-decisions.md#113-processingfetch-error-kind)也已确认：
失败记录不能随 package 回滚丢失；本轮已按该合同修改执行路径。

## 验证记录与证据边界

2026-10-12 的精简回归与同机小样本测量见[第五轮实施记录](2026-10-12-fifth-simplification-results.md)；
函数耗时改善不等于产品 Gate、真实 LLM 质量或整体吞吐已验收。

前一轮精简的完整门记录见[第二轮审计 5.5](2026-09-24-second-simplification-audit-and-decisions.md#55-2026-10-04-按文档实施)。
2026-10-07 常驻 Cell 的实施及统一验证记录见[设计文档](2026-10-07-resident-cell-runtime-design.md#验证记录)；
2026-10-05 的[并行脚本记录](2026-10-04-parallel-script-rpc-design.md#验证记录)对应已被替代的每 run 进程模型，不与本轮数字累加。
此前 3,349 unit/contract、484 PostgreSQL integration 属于 5.3 的历史基线，不与本轮定向测试或全量测试累加。
更早的 Runtime、目录迁移、流式挖词及精简测量保留各自输入、环境和日期。

早期 native sandbox canary 只证明当时的 adapter；该机制已删除，不能用旧结果证明当前 CLI/provider 能力。
本轮未触发真实付费模型、启用 Learning 或重置应用数据库；自动测试、真实模型质量与容量验证是不同证据。

Learning Frontier 测试会比较冻结前后的工作树源码；运行期间修改源码会报 `rollout_source_mismatch`，完整门应在源码静止时运行。
本机代理环境可能影响回环连接测试，integration 应按环境设置 `NO_PROXY=127.0.0.1,localhost`。

## 尚未取得的产品与容量证据

- [当前 policy](../config/topic-learning-policy.json) 为 `mode: disabled`。真实 train/validation/frozen-test 数据、F0、sealed replay、
  Gate A–E 与 calibration/throughput/cost 尚未评估；机制已接线不等于生产启用证据。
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
