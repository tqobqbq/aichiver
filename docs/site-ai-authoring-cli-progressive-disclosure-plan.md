# Site-AI Authoring：全库信任、CLI、原始 Packfile 与渐进式披露

> 状态：Historical / Superseded；只保留主线三真实模型实验与当时设计记录，不是现行目标或执行基线
> 最近更新：2026-08-24 JST（实验报告内部时间主要使用 UTC）

本文已被 `2026-08-24-code-redundancy-audit-and-fresh-refactor-plan.md` 取代。现行 Authoring 合同只以
`requirements-and-framework.md`、`script-authoring.md`、`architecture.md` 与
`site-ai-package-runtime-contract.md` 为准；下文所有 profile、候选架构、未完成 checklist 和“下一步”均只按历史上下文解释。

本文保留主线三“针对网站由真实 LLM 生成确定性脚本”的历史需求、候选架构、实验方法和逐轮结果。文中的“当前”均指相邻日期的
实验时点，不指现在的production tree；Pixiv语义评价也始终只是实验对照。项目当时尚未投入生产，实验实现只进入
`local_experiments/site_ai/`，胜出能力随后由新的fresh重构方案选择性迁入正式代码。

## 取代旧实验的最终决定记录（2026-08-24：正式数据库完整 SQL 与 DB-authoritative revision）

本节覆盖后文所有旧profile、round-local数据库、SELECT-only/read-only角色、私有candidate repository、attempt ref、accepted ref、
runtime pointer和`PackageTree`方案。历史日志保留当时事实，但不得继续定义正式目标。

- Authoring LLM直接连接**正式项目数据库**并拥有应用级完整SQL。不得擅自改成只读、SELECT-only、Apex-scoped、round-local
  clone或disposable database。模型可执行查询、DML、DDL、事务和普通数据库客户端支持的其他操作。
- Authoring SQL effect可能在代码review和activation之前永久提交；Reject、validation rollback、Cancel或package删除不提供通用
  rollback、diff或自动cleanup。Prompt只应提醒避免无必要破坏，不通过权限层限制模型。
- 模型直接使用普通CLI、数据库客户端、shell、Python、原packfile、真实网络和代理配置。正式目标为零自定义Site-AI MCP、零旧
  Artifact/Apex投影broker和零无必要credential hiding。若上游Codex运行环境物理上无法直连，只允许不改变权限和数据面的最小relay。
- candidate仍是Git外普通可写目录，但宿主复用正式单一`packages.git`并直接提交Git commit。commit OID是业务revision identity；
  Git tree/blob OID只作为Git内部写入、读取和no-op判断事实。
- `llm_jobs.candidate_commit_oid`保存当前candidate revision。job ref绑定`job_id + claim_epoch`，只保留current/best等最小reachability；
  不保留永久attempt ref。
- 非零package的current source只由数据库`site_ai_packages.current_commit_oid`表示。Git ref只保持commit reachable；不存在moving
  accepted ref或runtime current pointer。runtime/frontend目录是commit-addressed可重建cache。
- Package 0直接随主项目Git和应用deployment运行；没有candidate、accepted ref、独立deployment、source digest或runtime pointer。
- `PackageTree`、`tree.py`全部功能、candidate/tree digest、bytes snapshot、stable tree capture、custom materialization/restore和release
  integrity scan全部删除，不抽取同类替代层。静态/dynamic validation直接读取exact Git commit export。
- 浏览器静态文件必须进入被审核commit；activation不运行非确定性build，也不保存aggregate materialized tree digest。
- 当前dirty tree可直接继续修改；本计划不要求WIP snapshot、回退分支或兼容双栈。

## 此前实验基线（2026-08-23：storage-model refactor）

以下内容记录此前实验基线；凡与上节冲突，以2026-08-24决定为准。`v19a`、`v20a` 与 `v21a` 已依次完成真实 Luna max 探索；其中 `v21a` 首次稳定通过 Git commit、static 和
`prepare -> trial -> rollback`，进入 Pixiv storage-model evaluator 与同轮 Repair。该轮随后暴露出 evaluator 将官方 AJAX 详情 URL
误判为非详情、并把 tag metadata 当作 listing 的实验偏差；这些偏差已修正。下一 fresh 轮从 v11/v9 协议开始，继续评价模型是否推断
出源站的真实持久数据模型，而不是把“相同数据零写”提升为正式核心检查。

- 当前 local progressive Site-AI 实验使用普通、可写的 `workspace/candidate/` 文件和本轮私有 Git repository。candidate 目录中不得有
  `.git`；repository、index、refs、lock、验证 checkout 和临时导出都位于本轮 round root，round 结束一并清理，不跨轮继承。
- 在第一次需要版本之前，宿主在 candidate materialization 后初始化 Git。每次 `submit` 或 repair turn 结束且模型及其子进程稳定后，
  宿主持有现有简单独占 lock，在锁内审计并提交 exact candidate directory；Git commit OID 是版本身份，`current`、`best` 和每次
  `attempt` 是 Git refs。相同 tree 可以复用已有 commit，但 attempt ref 仍被记录。
- 宿主从该 immutable commit 导出新的私有 read-only validation directory，随后释放锁，再运行 portability、static、dynamic
  `prepare -> trial -> rollback` 和当前 Pixiv deterministic semantic benchmark。验证绝不针对仍可写的 model authoring directory，也不
  持有 candidate lock 的整个验证时段。Git、lock、commit、ref、restore 或 export 无法证明时必须 fail closed，不能进入 repair。
- 语义或技术 validation 回归时，宿主在锁内用 Git restore/reset 到 `best` commit，并恢复 candidate 的可写状态供下一次 model turn
  编辑；最终候选也由选定 commit 的 Git archive/export 产生。验证 checkout 与最终导出均核对文件列表、内容和 `0644`/`0755` mode；
  checkout 的文件对应 `0444`/`0555` 的只读 mode。
- progressive workflow 删除 `SemanticCandidateCheckpoint`、自定义 bytes tree、candidate tree digest、snapshot materialization 和
  custom restore/export path。生产动态 validator 内部或当前 deterministic Pixiv evaluator 内部残留的 legacy `PackageTree` 仅是内部
  compatibility detail，不是实验 candidate 的版本管理、比较、恢复或导出协议。
- 当前实验 profile 为 `aichiver-site-ai-progressive-cli-generation-v13`，Pixiv evaluator 为
  `aichiver-generated-candidate-functional-evaluation-v11`，feedback schema 为 `site-ai-validation-repair-v8`；candidate feedback 使用
  `commit`/`*_commit`，不把内部 evaluator 的 `candidate_digest` 作为版本
  身份暴露给 model。
- `local_experiments/site_ai/evaluate_generated_candidate.py` 仍是当前 Pixiv benchmark 的单一确定性 semantic oracle。它不定义通用
  Site-AI contract 或生产 workflow；不增加第二个 reviewer LLM，始终保持单一 generator LLM + deterministic Pixiv evaluator loop。
- 正式 runtime 不做“相同数据是否全 package 零写”的检查，也不把它作为 acceptance gate。`store_response_if_changed` 的正式边界
  仅是：同一 request identity 的 normalized response bytes 与持久 Capture metadata 相同，才复用最新 Capture、不新增 Capture；
  它不检查自定义表、URL、Artifact、文件或外部依赖。replay 与 before/after state comparison 只允许保留在
  `local_experiments/site_ai/evaluate_generated_candidate.py`，用于 Pixiv repeated/changed cases 的有界实验测量；它们不能成为
  production acceptance gate、通用 SDK requirement、approved cross-site note 或“绝对零写”证明。
- 新轮要求模型先推断源站的稳定实体、身份、关系、版本和 discovery cursor，再决定存储结构。存储优先级是：优先使用
  package-owned 自定义关系表、主键/唯一键/外键和必要索引；其次用 Capture/Artifact 保存大正文、源响应和媒体并由表引用；再次才是
  额外依赖或 `ctx.resources` 下的 package-owned 文件。正式上下文提供持久可写的 `ctx.resources`，而 package code 本身不可变。
  authoring 可建立 `candidate/resources/`，但生成数据库、缓存和运行数据必须由 package-local `.gitignore` 排除，绝不能进入
  candidate commit；只跟踪静态资源或占位符，ignored 文件也不得藏在其他目录。资源文件状态不参与 root transaction rollback；package
  必须明确它的 format、atomic write、migration、recovery 和永久删除 lifecycle。
- Pixiv storage-model 判据从本轮实际 source-shaped response 私下导出，不预设 Pixiv 表名或字段名。模型可见的反馈只能是有界的
  布尔、计数和比例，不能包含 source URL、ID、标题、正文、字段名、原始行或 evaluator 答案；没有自定义表时，除非候选能证明同样紧凑、
  可更新的 Capture/Artifact 或结构化资源表示，否则报告 `source_storage_model_missing`。
- Git、lock、commit/ref、read-only export、worker 或 rollback 的 host/infrastructure identity/orchestration 故障必须 fail closed 并
  结束当前 round；没有 typed candidate-local evidence 时不得伪装为 `lifecycle_rollback_failed` 或触发无穷 candidate Repair。
- Prompt 没有 character、byte 或 token 硬目标。先完整、准确、无歧义地满足需求，再删除重复和无决策价值的文字。

---

## 1. 项目目的

本项目不是为某一个评测站点手工写出一个高分脚本，而是精进一套**正式上线后仍能独立工作**的 Site-AI Authoring
能力。模型应当能够面对任意网站，依靠当前产品真实提供的数据库、归档、网络、源码、SDK 和系统工具：

1. 判断专用脚本是否具有持久产品价值；
2. 充分理解网站的实体、稳定身份、关系、正文、媒体、分页和更新语义；
3. 生成简洁、完整、确定性、可维护的 package；
4. 最大程度保存真正有价值的信息并去除冗余；
5. 判断是否值得配置主动 periodic discovery；
6. 在权威静态和动态验证失败后，依据当前失败事实继续修复；
7. 将可跨站复用的新经验提交为候选知识，由宿主审核后再用于未来轮次。

评价对象是**模型在当前产品版本中的真实能力**，不是 Prompt 对当前网站答案的记忆程度。

---

## 2. 规范性原则

本节是本方案最重要的解释入口。后文设计与实验不得与这些原则冲突。

### 2.1 生产等价能力优先

每一轮模型应看到当前正式候选版本在生产中本来会拥有的能力，而不是为了评测方便而人为削弱能力：

- 完整应用数据库和任意 SQL；
- 全部原始 Artifact packfile；
- GET/POST request/response Artifact；
- 当前正式源码、SDK、模板和通用文档；
- 当前已批准的通用知识；
- 系统 Python、shell、已安装依赖和普通文件工具；
- 真实网络、Web Search、浏览器或其他正式可用能力；
- 完整代理池信息及正式运行环境本来会提供的配置。

实验隔离的目的不是制造一个能力受限的模型，而是确保每轮只测量**当前版本本身**。

### 2.2 “泄漏”只指跨轮次评测污染

本项目所说的“防泄漏”不是数据保密，也不是阻止模型读取其他 Apex 或 packfile 区间。

以下内容**不属于泄漏**：

- 其他 Apex 的数据库行和 Artifact；
- 同一 packfile 的任意区间；
- POST request body、无引用 tail 或其他正式数据；
- 当前版本正式源码和通用文档；
- 当前版本已经审核合入的通用改进；
- 当前批准的通用知识；
- 真实网络响应和公开资料。

真正禁止的是能让本轮直接获得前轮答案或迭代过程的材料：

- 前轮 candidate、模型消息、工具输出和分析总结；
- 前轮评测报告、失败原因、人工评价、成本对比和调试日志；
- 根据前轮表现追加的当前站点特异提示、字段答案、接口答案或补丁说明；
- 私有评分代码、参考答案、验收判据和目标站点特异测试；
- Git 历史、`.artifacts/`、`local_experiments/`、历史日志和旧设计记录；
- 未经审核的前轮知识候选。

前轮促成的**通用改进**一旦经过审核，成为当前生产候选版本的代码、通用 Prompt、工具或批准知识，就属于真实产品能力，
后续轮次可以正常看到。禁止的是额外泄露“为什么这样改、前轮做错了什么、当前站点正确答案是什么”。

### 2.3 显式全库信任与正式数据库完整 SQL

Authoring LLM是受信任操作者，不建立Apex数据保密边界，也不建立数据库写权限边界：

- SQL不按当前Apex裁剪；
- 模型直接使用正式项目数据库和应用级完整SQL，不创建round-local数据库、影子库、只读role或SELECT-only gateway；
- SQL调用之间保留真实已提交状态，模型可以创建/修改/drop表、写业务数据或平台表；
- 平台不对任意Authoring SQL提供通用rollback、自动snapshot restore或cleanup；
- packfile不做range projection、零填充或按Artifact授权，模型可以读取所有物理区间；
- packfile可以只读挂载以避免误修改持久归档，但这不是数据保密或Authoring能力限制。

该选择意味着Authoring发生在人工代码Accept之前也可能已经改变正式数据库。validation只回滚其自己的root transaction，不能撤销
此前SQL。实验和正式文档必须直接呈现这一产品事实，不能继续把disposable database隔离误写为目标合同。

### 2.4 Prompt 说明目标，不替模型编排算法

Prompt 必须准确说明：

1. 最终目标；
2. 当前阶段目标；
3. 已知真实事实；
4. package 契约和不可违反的不变量；
5. 可用能力及其准确语义；
6. 最终输出格式。

Prompt 不应规定缺乏平台依据的固定步骤，例如：

- 必须先查持久证据才能 live fetch；
- 必须按 `summary -> json_path -> range` 的顺序读取；
- 最多读取一个 guide、一个源码符号或一个知识主题；
- 只有出现“明确 blocker”才允许读取源码；
- 只能 patch 一次、validate 一次或使用某个固定解析器；
- 为当前站点暗示应抓取哪些字段、接口或实体。

可以提供少量高效范式，但必须明确它们是**建议而不是流程限制**。相信模型根据目标自行规划；实验评价模型是否做出了
高质量选择，而不是强迫模型复现宿主预设的调用序列。

### 2.5 渐进式披露按语义阶段进行

渐进式披露用于减少初始 token 和认知负担，不用于限制模型能力。

- Discovery 阶段只需要目标、数据库、packfile、网络和决定标准；
- 模型决定 `generate` 后，再披露 package 契约、SDK、hooks、模板、当前生产源码和 candidate；
- validation 失败后，再披露当前失败事实；
- 模型在已披露阶段内可自由读取任何相关内容。

披露边界应对应真实阶段职责，而不是任意工具配额。

### 2.6 工具 surface 必须收敛

能由普通 SQL、文件系统、shell、Python 和现有程序组合完成的事情，不应继续增加专用 MCP：

- 表查询统一为 SQL；
- Artifact 内容直接读取原 packfile；
- candidate 使用普通文件操作；
- 源码、SDK、guide、模板和知识使用普通只读文件；
- 数据处理由模型自行编写程序；
- 阶段结果优先使用严格最终 JSON。

正式基线为**零自定义Site-AI MCP**。阶段完成使用严格最终JSON，candidate使用普通文件，SQL使用普通数据库客户端/CLI，网络
使用普通客户端。旧workflow/tool MCP、MCP JSON-RPC、tool catalog和data projection全部删除。只有上游Codex物理运行环境确实无法
直连时，才允许不改变权限、数据范围或结果语义的最小relay/adapter；它不是产品broker或安全边界。

### 2.7 原始 bytes 不复制、不编码、不装进 transcript

Artifact 已经连续、原样存储在 packfile 中。模型通过 SQL 获得：

```text
artifact_file
artifact_offset
artifact_size_bytes
```

然后自行使用 `os.pread`、流式读取、`mmap`、`dd` 或其他程序处理。不得把默认流程设计成：

```text
Artifact -> 逐 Artifact 临时文件 -> base64/JSON/MCP -> 模型
```

原因包括：

- 单个 Artifact 或 packfile 的逻辑上限接近 `2^40 - 1` bytes，约 1 TiB；
- 复制会增加时间、空间、清理、一致性和 durability 问题；
- base64 增加体积和 token；
- 模型可以只读取真正需要的区间并流式解析；
- 大型 bytes 不应进入模型 transcript，只有模型生成的有界分析结果需要进入上下文。

### 2.8 探索与实现应连续，但阶段目标要清楚

Discovery 只负责判断 `generate / skip`。代表性证据足以做决定时，应结束 Discovery，把详细接口、字段、分页、媒体和
实现逆向留给同一 session 的 Authoring。这里是效率目标，不是禁止继续核实关键证据。

Authoring 应尽早形成一个最小完整 candidate，再用证据迭代，而不是把全部时间用于无边界探索，最后没有可验证产物。
这同样是通用效率原则，不暗示任何站点答案。

### 2.9 同一 conversation 保留连续上下文

`decide -> author -> repair` 默认使用同一个真实 Codex session：

- Discovery 已获得的网站证据不需要重新输入；
- Authoring 只追加新的契约和可写 candidate；
- repair 只追加当前 validation 失败；
- 时间片结束可以 resume 同一 session 和同一 workspace；
- session identity 变化必须失败，而不是无声开启新模型上下文。

### 2.10 宿主验证是权威完成门

模型的 `submit` 只表示“候选已准备好交给宿主验证”，不表示已经正确。

宿主必须对 exact candidate bytes 执行：

```text
static package contract
prepare
trial
rollback confirmation
```

失败后将当前、精简、可操作的失败事实写入 `validation/latest.json`，模型在同一 session 中修复。
只有静态检查和真实 `prepare -> trial -> rollback` 均成功，candidate 才能进入人工 review。

### 2.11 通用知识必须经过晋升

模型可在本轮提出通用知识候选，但不能直接修改已批准知识。候选必须：

- 跨站或至少跨同类站点复用；
- 不包含当前域名、URL、ID、选择器、candidate 代码和轮次细节；
- 不重复主 Prompt、SDK 或现有文档；
- 经宿主审核后才进入未来轮次。

### 2.12 不引入装饰性 Hash

不得为了日志标签、Prompt 对比、普通缓存、报告去重或“看起来可校验”而新增 SHA-256/digest。
只有 Artifact 内容身份、candidate/package 不可变身份、真实 CAS 或敌对边界完整性等项目内部必要不变量才允许 hash。

### 2.13 初始抓取种子只定义数据准备，不定义产品范围

本地真实实验可配置零条、一条或多条 URL，让宿主在模型启动前通过正式 capture 流程写入数据库和 Artifact。这些 URL
以下简称**初始抓取种子**。它们唯一的特殊性是“宿主选择先抓取了这些页面”；一旦持久化，它们就只是数据库中普通的已有观察。

必须严格遵守：

- 种子不是模型任务清单、入口族、coverage obligation、路由白名单或验收列表；
- 种子数量、顺序、路径和页面类型不具有产品定义含义；
- 模型可以把任意已有页面作为探索起点、Codec 样本或线索，也可以完全忽略；
- Prompt 不披露种子列表，也不得要求逐条调查、支持、重新提交或返回证据；
- Discovery 只返回 `action` 和 `reason`，不得包含按种子编号的 coverage；
- periodic 不需要覆盖种子集合；语义 evaluator 不按种子逐项构造必过案例；
- evaluator 应从候选自己的周期输出、数据库普通已有证据和候选实际发现链中动态选择有界代表性 URL；
- 正确 package 的产品定义应由 apex、subject 和真实网站结构决定，理论上不因种子为零、一条或多条而改变。

黑箱模型可能因起始证据不同而产生不同探索轨迹和候选，这是实验方差，不得由宿主进一步固化成特殊语义。


### 2.14 Candidate与package revision只使用Git commit OID和数据库current truth

candidate是模型正在修改、尚未批准的普通目录。项目彻底删除`PackageTree`、`tree.py`、entry bytes、tree digest、stable tree
capture、snapshot目录、custom materialization和restore协议，不抽取同类替代层。

正式实现复用单一`packages.git`：

```text
模型修改普通candidate目录
-> 模型turn及子进程结束
-> 宿主持有job锁并使用job-private Git index
-> git add -A
-> git write-tree
-> tree与current commit相同则复用current commit
-> 否则git commit-tree并CAS更新job current ref
-> 从exact commit导出目录并释放锁
-> static + prepare/trial/rollback
-> 合格时更新best；回归时恢复best
-> 人工Accept后由DB activation transaction更新current_commit_oid
```

模型workspace不含`.git`。job ref路径绑定`job_id + claim_epoch`，只保留current/best；不保留永久attempt ref。Git commit OID是
candidate revision identity，Git tree/blob OID不进入额外业务字段。

人工Accept不推进moving accepted ref。宿主创建immutable package revision ref仅用于reachability，确保runtime export可用后，
activation transaction把`site_ai_packages.current_commit_oid`从expected predecessor切到reviewed commit。runtime export由commit OID
派生且没有current pointer。Package 0完全不进入此流程。

### 2.15 “真实语义质量错误”只属于当前 Pixiv 实验

`local_experiments/site_ai/evaluate_generated_candidate.py` 是本次 Pixiv 调试实验的宿主侧确定性对照程序。它可以使用当前站点的
真实响应、Pixiv 特定结构和人工写入的判据，帮助判断这一轮模型产物是否接近本次实验目标。它不是通用产品契约，也不进入项目上线后的
正式生成或运行流程。

必须遵守：

- Pixiv semantic evaluator 和它产生的 semantic issue code 只在当前 Pixiv 实验中使用；
- 不把这些站点特定判据提升为正式 Site-AI workflow、SDK、package contract 或跨站 Prompt；
- 不把 evaluator 的 Pixiv 答案写入批准全局笔记；
- 当前实验仍由宿主确定性 evaluator 检查，不增加第二个 LLM 做开放式语义评审；
- 正式流程只保留可通用、可确定执行的静态契约、生命周期、事务、返回类型、持久化和运行时不变量检查；
- 对站点内容是否“足够完整”的开放判断，不在本轮设计新的生产机制。

因此，当前 `submit -> Pixiv semantic evaluation -> repair` 只是一种实验测量回路，用来优化生成模型、工具和通用 Prompt；它不定义
未来产品必须存在的第二评审模型或通用 semantic oracle。

---

## 3. 候选目标架构

```text
可选初始抓取种子 -> 普通持久证据
    |
    v
Discovery / Decide
    |  generate
    v
Authoring
    |  submit
    v
Host lock + Git commit
    |
    v
Host static + prepare/trial/rollback
    |  failure                | success
    v                         v
Repair (same session)      Human review
    |                         |
    +---------- submit -------+
```

### 3.0 关键术语：candidate、Git commit 与 validation feedback

**candidate** 在本文中专指 Authoring/Repair workspace 内的普通 `candidate/` 目录，即模型正在生成和修改、尚未被宿主接受的
完整站点脚本 package。它不是候选 URL、候选样本或某个待抓页面。目录中通常包含 `router.py`、`lifecycle.py`、实际 handler，
以及需要时的 `periodic.py`、frontend 或其他模块。

模型结束一个`submit` turn后，宿主确认模型及子进程退出，再短暂取得candidate/job锁；宿主使用正式`packages.git`和job-private
index提交目录。**Git commit OID是该候选revision的业务身份**。验证针对该commit导出的普通目录，不读取仍可编辑的candidate。
最佳版本只保存best ref；退化时恢复best。比较、恢复、导出和review使用Git，DB job保存candidate commit。

锁只协调candidate、index、commit和job ref的短状态转换。人工Accept后，immutable package revision ref只保证object reachable；
数据库`current_commit_oid`是运行revision唯一真相。不存在accepted ref、runtime pointer、`PackageTree`、tree digest或第二套snapshot。
在该段实验记录形成时，正式核心仍保留这些旧链路；后续source cutover由取代本文的新方案执行。本句不描述现在的production tree。

**validation feedback** 是宿主技术验证失败后写入 `validation/latest.json`、供同一模型 session 下一轮 Repair 使用的结构化信息；
它不是用户反馈、训练标签或网站返回值。正式流程只反馈静态 package contract、`prepare/trial/rollback`、候选本地 traceback 和宿主
基础设施分类，不包含一个通用“网站真实语义 oracle”。若 dynamic/semantic 子进程输出不成结构、Git commit 身份不匹配，或故障只能
归因于 host orchestration，则它是 host validation failure：记录后停止该 round，不能消耗模型 Repair turn。

当前 Pixiv 实验可额外运行手写的确定性 semantic evaluator，用来衡量本轮脚本是否保存了正文、身份、媒体、分页、增量和版本状态。
这些所谓“真实语义质量错误”及其逐案例 diagnostics **只属于当前 Pixiv benchmark**：不进入正式生成/上线流程，不合入核心
validation contract，也不泛化成所有网站的宿主判断。当前实验不增加第二个 Reviewer LLM；生成和 Repair 始终由同一生成模型完成，
宿主 evaluator 只是确定性实验测量程序。

“最多 48 行、每行最多 64 个事实”也只约束当前 Pixiv evaluator 写给模型的 diagnostics 投影：48 是所有 diagnostic group 合计的
JSON case row 数，64 是单个 row 的最大键数且包含 `case`。一个事实是实验 evaluator 计算出的布尔、计数、比例、受控状态，或
“某值是否存在”。该限制不是正式产品协议、不是 Prompt 长度目标，也不限制 evaluator 自身的测试数量。

### 3.1 可选种子必须只通过真实流程形成普通证据

配置的初始抓取种子不复制到 Prompt。宿主只负责通过正式 archive capture 流程把它们变成与其他抓取结果等价的真实事实：

```text
ApexDomain
FullDomain
GetUrl / GetUrlState
GetCapture
Artifact
ArtifactFile / packfile bytes
```

Prompt 只追加代码读取的：

```text
apex_domain_id
apex_domain
subject_term
```

`subject_term` 必须从主题配置文件读取并由代码拼接；不得针对当前站点手工写 Prompt。`seed_urls` 允许为空，且不进入
`public_document`、Discovery schema、Authoring Prompt 或逐项 validation。模型只能通过普通 SQL/Artifact 关系偶然发现这些页面，
与发现数据库中的任何其他 URL 没有区别。

### 3.2 Discovery 工作区

初始工作区只包含：

```text
.site-ai/config.json
DISCOVERY.md
GLOBAL_NOTES.md
bin/site-ai
```

模型拥有：

- 完整 SQL；
- 原 packfile 只读路径；
- live fetch；
- 真实代理池；
- Web Search 和系统程序；
- 普通可写 scratch/workspace。

此阶段不披露 package 契约、SDK、hooks、模板和 candidate。严格最终输出为：

```json
{"action":"generate","reason":"..."}
```

或：

```json
{"action":"skip","reason":"..."}
```

### 3.3 Authoring 工作区

模型选择 `generate` 后，在同一 workspace 和同一 Codex session 中新增：

```text
AUTHORING.md
candidate/
bin/site-ai-check
bin/site-ai-codec
reference/INDEX.md
reference/docs/
reference/sdk/
reference/templates/
reference/package-0/
reference/source/
knowledge/
```

`AUTHORING.md` 是简短入口，不重复所有细节。模型可按需读取：

- 权威产品与运行时文档；
- exact SDK source；
- 默认 HookChain；
- minimal/standard/full 模板；
- Package 0；
- 当前生产源码；
- 当前批准知识。

严格最终输出为：

```json
{"action":"submit","reason":"..."}
```

或：

```json
{"action":"refuse","reason":"..."}
```

### 3.4 Repair

宿主 validation 失败后写入：

```text
validation/latest.json
```

其中只包含当前失败的：

```text
attempt
stage
error_kind
message
```

模型继续使用同一 candidate、同一证据和同一 session 修复。每次 repair 后重新对完整 candidate 执行权威验证。

### 3.5 时间片

长 Authoring/Repair 回合可分为多个时间片：

- 每片结束时保存 partial JSONL、stderr、session ID 和 candidate inventory；
- 未产生终态但 session 可恢复时，继续同一 session；
- 时间片不是新的独立轮次，不得重新注入前轮材料；
- continuation 只提醒当前阶段目标和已有 workspace，避免重复长 Prompt；
- 时间片数量和长度属于实验参数，不是 package 业务限制。

---

## 4. 数据面

### 4.1 CLI

该阶段提出的数据面目标如下；当时local experiment仍有round-local实现，后续由取代本文的新方案删除：

```text
site-ai sql
site-ai routes
site-ai fetch
site-ai info
```

#### `site-ai sql`

直接对正式项目数据库执行应用级完整SQL，支持`jsonl/json/tsv`输出，也允许普通数据库客户端。它不是Apex-scoped、只读或
round-local能力。convenience view只减少token，不是权限边界。SQL effect按真实数据库事务语义立即生效，Authoring结束、Reject或
validation rollback不自动撤销。

#### `site-ai routes`

列出 direct 和完整代理池配置。代理坐标在显式全库信任模式下不是泄漏。

#### `site-ai fetch`

发起非持久 live fetch：

- response body 以原始 stdout bytes 流出；
- 小型 metadata 输出到 stderr；
- 模型可直接 pipe 给自己的 Python 或其他解析器；
- 不创建逐响应临时 body 文件；
- 需要持久化时应走正式 archive capture，而不是把 authoring scratch 当归档。

### 4.2 Convenience view

当前实验创建：

```text
public.site_ai_authoring_capture_evidence
```

它统一关联：

- Apex/FullDomain/URL；
- GET response Artifact；
- POST response Artifact；
- POST request Artifact；
- Capture 时间、状态码和 Content-Type；
- Artifact file/offset/size。

主要列：

```text
apex_domain_id
apex_domain
full_domain
url_id
url
path
capture_kind
capture_id
artifact_role
started_at
finished_at
http_status
content_type
final_url
proxy_endpoint_id
artifact_id
artifact_content_key
artifact_file
artifact_offset
artifact_size_bytes
```

该 view 不是唯一查询入口。模型可以直接查询全部原表和系统 catalog。

### 4.3 Packfile locator

当前 Artifact 物理身份：

```text
Artifact.id = (file_id << 40) | offset
```

布局：

```text
[0 sign bit][23-bit file_id][40-bit offset]
```

`Artifact.content_key` 的前 5 bytes 保存 40-bit `size_bytes`。完整范围是：

```text
[artifact_offset, artifact_offset + artifact_size_bytes)
```

模型直接读取 SQL 返回的真实 `artifact_file`：

```python
import os

fd = os.open(artifact_file, os.O_RDONLY)
try:
    body = os.pread(fd, artifact_size_bytes, artifact_offset)
finally:
    os.close(fd)
```

大文件应由模型自行流式处理：

```python
position = artifact_offset
remaining = artifact_size_bytes
while remaining:
    chunk = os.pread(fd, min(4 * 1024 * 1024, remaining), position)
    if not chunk:
        raise RuntimeError("packfile ended before Artifact range")
    consume(chunk)
    position += len(chunk)
    remaining -= len(chunk)
```

平台只教授 locator 语义和少量范式，不规定块大小、解析器或读取顺序。

---

## 5. Prompt 表达规范

### 5.1 推荐结构

一个阶段 Prompt 应按下列顺序表达：

1. **阶段目标**：这次最终需要做出什么结果；
2. **目标上下文**：代码提供的 `apex_domain_id/apex_domain/subject_term`；
3. **真实能力**：SQL、packfile、fetch、文件、源码或 validation evidence；
4. **硬契约**：只有平台真实要求的接口、事务、返回值和最终 JSON；
5. **质量目标**：实体、稳定身份、正文、媒体、关系、时间、去冗余和 periodic 价值；
6. **非强制效率建议**：批量查询、代表性证据、尽早形成 candidate；
7. **终态格式**：严格 schema。

### 5.2 表达要求

Prompt 应：

- 使用准确、短而完整的陈述；
- 区分“必须”“建议”“可用能力”；
- 说明工具语义而不是重复完整 schema；
- 让模型无需大量读源码就能正确开始；
- 同时允许模型在需要时阅读全部当前源码；
- 不把当前网站的预期字段、接口或答案写进去；
- 不复制初始抓取种子 URL，也不暗示其数量或页面类型；
- 不包含前轮结果或调试结论；
- 不设置任意字符、字节或 token 硬上限；先完整、准确、无歧义地覆盖真实需求，再删除重复和无决策价值的文字，使 Prompt
  达到满足需求后的最短形式；
- 不把 token 节省目标变成破坏质量的硬配额。

### 5.3 Discovery 的通用效率表达

可使用以下原则性表述：

> 本阶段只需判断专用 package 是否有持久价值。使用足够的代表性真实证据作出可靠决定；详细接口、字段、分页、媒体和
> 实现逆向可以在 `generate` 后继续。相关 SQL 和网络检查可批量执行。以上是效率建议，不限制你继续核实影响决定的证据。

### 5.4 Authoring 的通用效率表达

可使用以下原则性表述：

> 在理解基本契约后尽早形成一个最小完整、可编译的 candidate，再根据证据迭代。不要因为追求穷尽式站点地图而一直没有
> 可验证产物。你仍可自由使用 SQL、packfile、网络、源码和系统程序完成必要探索。

这些表述针对所有网站，不包含 Pixiv 特异答案。

---

## 6. 每轮净化与审计

每轮自动创建新的：

```text
数据库及角色
Artifact root
workspace
candidate
Codex home
Codex session
report directory
```

模型工作区可以包含当前正式候选版本，但不得包含：

```text
.git/
.artifacts/
local_experiments/
历史报告
前轮 candidate
前轮模型 JSONL/终态
评测脚本和参考答案
前轮知识候选
目标站点特异调试说明
```

Workspace audit 扫描：

- 禁止路径；
- 前轮 round 名；
- 当前实验代理坐标；
- 初始抓取种子 URL（只防宿主直接披露，数据库中的普通持久证据不受此限制）；
- 历史实验路径；
- symlink 和异常宿主披露。

数据库和 packfile 内容明确排除在“评测泄漏”判定之外。

---

## 7. 权威验证与评价

### 7.1 Contract validation

静态检查至少覆盖：

- candidate tree 可捕获；
- Python 可编译；
- `router.py:route(ctx, url)`；
- `lifecycle.py:prepare(ctx)`；
- `lifecycle.py:trial(ctx)`；
- handler 必要接口；
- 可选 periodic/frontend entry shape；
- import contract。

### 7.2 Dynamic validation

使用生产 `TrustedPackageWorker` 对 exact frozen candidate 执行：

```text
prepare -> trial -> rollback
```

只有返回 `ValidationRolledBack` 才成功。

### 7.3 当前 Pixiv 实验的确定性质量评价（非生产流程）

以下有限预算的代表性 URL 检查只属于当前 deterministic Pixiv experiment：它不是通用 package contract、生产 validation workflow，
也不需要第二个 reviewer LLM。通过 contract 只是该实验的最低门槛；实验再评价：

- 主要实体是否完整；
- 稳定 source identity 是否正确；
- 作者、作品、系列、标签和媒体关系是否准确；
- 正文与最高质量 reader-facing media 是否保存；
- 时间是否记录真实 observation/capture time；
- 分页、增量和更新语义是否成立；
- 是否避免导航、推荐、模板、重复载荷和可重建标记；
- 晚到粗粒度数据是否会覆盖已有丰富数据；
- render/readback 是否可用；
- periodic 判断是否具有真实持久价值；
- 代码是否简洁、通用、可维护。

---

## 8. 实验指标

每轮至少记录：

```text
模型与 reasoning effort
阶段耗时
输入/缓存/输出/reasoning tokens
普通命令调用数与失败数
SQL 次数、行数和输出大小
packfile 实际读取字节与区间
live fetch 次数与响应字节
读取的参考文件和字节
candidate 首次出现时间
candidate 文件数与源码字节
时间片数量
静态/动态 validation 次数
repair 次数
最终质量评分
是否存在评测污染
```

当前 timeout slice 没有 `turn.completed` 时，Codex CLI 的普通 telemetry 可能缺少 token 总数；实验 harness 还需从 partial
JSONL/rollout 的最新 `token_count` 恢复阶段用量，不能把 `0` 当成真实零消耗。

---

## 9. 当前实现

### 9.1 已新增实验实现

```text
local_experiments/site_ai/site_ai_cli_runtime.py
local_experiments/site_ai/codex_cli_turn.py
local_experiments/site_ai/candidate_check_cli.py
local_experiments/site_ai/candidate_git.py
local_experiments/site_ai/evaluate_generated_candidate.py
local_experiments/site_ai/progressive_cli_generation.py
```

已实现：

- 完整数据库 CLI；
- GET/POST request/response convenience view；
- 原 packfile direct read；
- raw-byte live fetch；
- 零 Site-AI MCP 的真实 Codex CLI 回合；
- Discovery 与 Authoring 两阶段 workspace；
- 同一 Codex session resume；
- 严格 `generate/skip` 和 `submit/refuse` schema；
- Authoring/Repair 时间片；
- host config 在每个 Codex 进程后恢复；
- 静态 package validation；
- 生产 `prepare -> trial -> rollback` 动态 validation；
- validation feedback 和同 session repair；
- workspace 污染审计；
- 每轮数据库、角色、workspace 和 Codex home 清理。

### 9.2 核心 Codex 运行时改进

真实 Luna/Terra/Sol 模型在隔离 Codex home 中还依赖当前模型 catalog 和本机 provider 网络环境。当前实现已增加受控投影：

- 每轮创建 fresh、匿名、隔离的 `CODEX_HOME`，继承本机认证与所选 provider 的 allowlisted transport；
- 当前 progressive 实验显式不复制 `models_cache.json`，并在启动前断言它不存在；模型 catalog 由 provider/CLI
  当前运行时获得，turn 后生成的非会话 runtime cache 经过审计并清除；共享 home helper 仍保留可选 catalog copy，
  但当前实验不启用；
- provider 投影只保留所选 provider 的受控 transport、内建 `openai_base_url`、`service_tier`、
  `enable_request_compression` 以及 allowlisted proxy/CA/SSL 环境；认证可来自 `auth.json` 或 provider 声明的环境引用；
- CLI 启动参数只覆盖 `model` 与 `model_reasoning_effort`；
- 不从源 home 复制 sessions、history、memory、skills、plugins、hooks、rules、logs 或用户指令；
- 每次 Codex 进程后恢复宿主生成的安全 `config.toml`，避免 CLI 写回运行时 convenience 字段阻断同 session resume；
- permission profile 可显式开放 direct network 和原 Artifact root 的只读路径；
- 当前实验通过显式参数启用全库信任；胜出后正式 Authoring 流程也必须显式采用该模式，而不是依赖默认值猜测。

相关代码与测试当前位于重构后的：

```text
src/aichiver/site_ai/authoring/agents/codex/home.py
src/aichiver/site_ai/authoring/agents/codex/provider.py
src/aichiver/site_ai/authoring/agents/codex/turn.py
local_experiments/site_ai/codex_cli_turn.py
tests/unit/site_ai/authoring/agents/codex/
local_experiments/site_ai/tests/
```

---

## 10. 当前实验进展

以下事实按 round 记录。失败必须区分“模型质量失败”和“实验基础设施失败”。

### 10.1 原多 MCP 基线

`pixiv-luna-max-v1` 使用旧多 MCP 生产链。预检成功，但真实生成在约 25.9 秒后以
`AgentGenerationError -> CodexAgentTurnError` 结束，没有形成可评价 candidate。该结果只证明旧调用链仍有基础设施问题，
不能用于判断模型脚本质量。

### 10.2 CLI preflight v1

Round：`pixiv-cli-preflight-v1`

结果：`ready`。

已证明：

- 三条配置的初始抓取种子先经过真实 archive capture，随后只作为普通已有证据；
- convenience view 能返回真实 locator；
- SQL 可关联 URL、Capture、Content-Type、status 和 Artifact size；
- `os.pread` 能直接读取原 packfile；
- MCP 使用数为 0；
- round-local 数据库和角色最终清理成功。

### 10.3 CLI preflight v2

Round：`pixiv-cli-preflight-v2`

结果：`ready`。

补充证明：

- Authoring bundle 净化预检通过；
- bundle 共 330 个文件，约 4.53 MB；
- 未发现初始抓取种子 URL、代理坐标、历史 round、`.artifacts/` 或 `local_experiments/`；
- 三个由种子形成的普通归档 Artifact 均可按 file/offset/size 直接读取；
- 静态与动态 validation preflight 后续已加入当前 harness。

### 10.4 真实 CLI v2

Round：`pixiv-cli-luna-max-v2`

结果：基础设施失败。

DevSpace 的 300 秒外层 observer 与内部模型 timeout 同时到达，父进程被终止而 Codex process group 暂时成为 orphan。
该 orphan 的 private rollout 只有 Prompt，没有 assistant response 或工具调用。随后已显式终止 orphan，并验证数据库、角色和
临时 workspace 清理。该 round 不包含模型能力证据。

### 10.5 真实 CLI v3

Round：`pixiv-cli-luna-max-v3`

Discovery 成功输出 `generate`：

```json
{
  "action": "generate",
  "reason": "Pixiv exposes thousands of matching illustrations plus hundreds of manga and novels across paginated, deterministic tag results. Captures and live detail pages return structured work IDs, authors, tags, series, dates, dimensions, reading metrics, related tags, identity metadata, and media locators, providing durable semantic indexing, delta discovery, and reader-facing acquisition beyond raw page archiving."
}
```

Discovery 指标：

```text
elapsed_seconds       287.173299
command/tool calls     54
input_tokens           516313
cached_input_tokens    451840
output_tokens          11373
reasoning_tokens       4732
total_tokens           527686
MCP calls              0
```

模型确实自行：

- 查询完整数据库 schema 和业务表；
- 从数据库中的普通已有证据自行发现可用探索起点；
- 关联 Capture/Artifact locator；
- 使用 `dd` 直接读取原 packfile；
- live fetch 标签页和详情页；
- 判断专用 package 具有持久价值。

随后 Authoring 未启动，因为 Codex 在首回合后向隔离 `config.toml` 写入 convenience 字段，第二阶段的安全复核将其判定为
`isolated Codex config contains unsafe settings`。该问题已通过“每个进程后恢复宿主投影配置”修复。

### 10.6 真实 CLI v4

Round：`pixiv-cli-luna-max-v4`

Discovery 再次成功输出 `generate`，效率明显改善：

```text
elapsed_seconds       124.063414
command/tool calls     23
input_tokens           258944
cached_input_tokens    213248
output_tokens          4570
reasoning_tokens       2002
total_tokens           263514
MCP calls              0
```

与 v3 相比，Discovery 时间约下降 56.8%，总 token 约下降 50.1%，同时保持了正确 `generate` 决定。
这支持“Discovery 只做价值判断，详细逆向留给 Authoring”的通用阶段表达。

Authoring 使用单个 900 秒回合，最终超时，捕获约 520,988 bytes JSONL：

```text
command executions     77
file-change events      2
command failures        5
terminal submit         无
```

模型已经开始形成 candidate，并读取 `candidate/site.py`、`router.py`、`lifecycle.py`、`no_fetch.py`、`periodic.py`，但未在
900 秒内产生终态。因此该 round 没有进入宿主 validation。结论是：同 session 渐进披露可行，但单个长 Authoring 回合不利于
可靠结算，需要保留 workspace 的可恢复时间片，并更早形成完整 candidate。

### 10.7 真实 CLI v5：首个完整动态有效结果

Round：`pixiv-cli-luna-max-v5`

最终结果：

```text
status    complete
outcome   submitted_dynamic_valid
repairs   0
database/roles cleanup   ready
```

Discovery 在 144.896676 秒内成功输出：

```json
{
  "action": "generate",
  "reason": "Pixiv exposes substantial, live-accessible material for this tag: 4,000+ illustrations, 500+ manga works, and 1,000+ novels, with stable work/user IDs, metadata, related tags, Pixpedia identity, and reader-facing media URLs. A dedicated package can materially improve structured preservation and update discovery beyond the three raw HTML captures."
}
```

Discovery 指标：

```text
command/tool calls     15
input_tokens           199604
cached_input_tokens    149504
output_tokens          5961
reasoning_tokens       3150
total_tokens           205565
MCP calls              0
```

Generic telemetry 将 3 次对显式允许的 Artifact root 绝对路径读取记为
`absolute_path_outside_reference`。真实 permission profile 已允许该路径，模型也成功读取，因此这是审计分类没有理解
“额外只读 packfile root”的观测误报，不是权限越界或评测污染。审计器需要加入 allowed read roots 语义。

Authoring 使用 4 个 300 秒上限的同 session 时间片：

```text
authoring-1   300.017647 秒；39 次 command execution；candidate 仍为空
authoring-2   300.026597 秒； 4 次 command execution；candidate 仍为空
authoring-3   300.039558 秒； 5 次 command execution、3 次 file change；形成 candidate
authoring-4   169.758850 秒；10 次 command execution；终态 submit
```

四片总墙钟约 1,069.84 秒（约 17 分 50 秒），始终保持相同 session identity。第三片形成的临时树包含 Python cache；
第四片在提交前将 cache 和测试残留删除，最终 candidate 为 6 个文件、26,745 bytes、796 行 Python：

```text
router.py             118 bytes
lifecycle.py          369 bytes
site.py             25,954 bytes
periodic.py            87 bytes
jobs/__init__.py       45 bytes
jobs/refresh.py       172 bytes
```

模型终态为：

```json
{
  "action": "submit",
  "reason": "Complete candidate is materialized and passes production static/load contract validation, representative archived listing parsing for all three Pixiv types, pagination and relation discovery, media capture/render smoke checks, exact admission checks, and compile checks. Generated caches and residue were removed."
}
```

上面的检查陈述是模型的提交理由；宿主独立确认的事实是：

```text
static validation                  ready
candidate files                    6
candidate bytes                    26745
dynamic prepare/trial/rollback     ready
prepare_trial_rolled_back          true
dynamic elapsed_seconds            0.473326
validation attempts                1
repair rounds                      0
```

Candidate 以必要的不可变 tree digest 绑定静态和动态 validation，并已导出到 round 报告目录。scratch database、角色、
workspace 和 Codex home 清理成功。

该 round 首次证明以下技术闭环已经 work：

```text
可选初始抓取种子形成普通归档
-> 全库 SQL / 原 packfile / live fetch Discovery
-> generate
-> 同 session 渐进式 Authoring
-> submit
-> 宿主静态 validation
-> 生产 prepare -> trial -> rollback
-> candidate 导出
```

但它尚未证明业务语义质量合格。静态和 rollback validation 只证明 package contract、加载和 lifecycle 结算成立；仍需宿主
独立审查并以有限真实执行评价实体、正文、媒体、关系、分页、更新、render、periodic 和去冗余质量。

Token 观测仍有缺口：前三个 timeout slice 没有 `turn.completed`，当前普通 telemetry 将其 usage 记为 0；第四片报告的
6,012,757 total tokens 是同 session 累计值而不是该片独立增量。实验 harness 必须从 partial JSONL/rollout 的最新
`token_count` 恢复每片和全流程的无重叠用量。

### 10.8 真实 CLI v6：代码重排后的启动基础设施失败

Round：`pixiv-cli-luna-max-v6`

结果：基础设施失败，未调用模型。

在全库代码重新布局后，本地渐进式 harness 仍按普通临时目录构造 workspace 和 `CODEX_HOME`，但当前生产 Codex runtime
要求它们位于宿主管理的匿名 session root 中，因此在约 7.40 秒后失败：

```text
CodexAgentTurnError: anonymous Codex CLI paths are invalid
```

三条可选种子的真实归档、全库 SQL、原 packfile、代理池、静态 validation preflight、动态 rollback preflight 和最终数据库清理
均成功；没有 candidate、session 或模型能力证据。随后 harness 改为使用当前生产
`prepare_site_ai_codex_runtime()` 分配匿名 session/workspace/home，并继续只继承认证和 provider transport。

### 10.9 真实 CLI v7：技术有效，但独立语义评价不合格

Round：`pixiv-cli-luna-max-v7`

技术结果：

```text
status                         complete
outcome                        submitted_dynamic_valid
总墙钟                         1180.071733 秒
candidate                      5 files / 16226 bytes
static validation              ready
prepare -> trial -> rollback   ready
repair                         0
跨轮污染审计                   passed
```

Discovery：

```text
elapsed_seconds        272.242457
command/tool calls      30
total tokens            801799
```

Authoring：

```text
elapsed_seconds        901.128827
command/tool calls     100
turn token delta       5360523
session total tokens   6162322
same session           true
```

模型自行声明已验证 detail API、media、render 和 pagination，但宿主之后运行的有限真实评价为
`needs_improvement`：

```text
listing_boilerplate_not_reduced
novel_high_fidelity_cover_missing
novel_render_text_missing
archived_media_not_available_in_render
```

这证明模型的 submit 理由、静态 contract 和 rollback validation 均不能替代真实业务语义完成门。Evaluator 前后核对 exact
candidate tree，确认评价没有生成 `__pycache__` 或修改 candidate。

### 10.10 真实 CLI v8：再次技术有效，语义仍不合格

Round：`pixiv-cli-luna-max-v8`

技术结果：

```text
status                         complete
outcome                        submitted_dynamic_valid
总墙钟                         1311.278997 秒
candidate                      5 files / 29319 bytes
static validation              ready
prepare -> trial -> rollback   ready
repair                         0
跨轮污染审计                   passed
```

Discovery：

```text
elapsed_seconds        339.522575
command/tool calls      44
total tokens            612269
```

Authoring：

```text
elapsed_seconds        965.295585
command/tool calls      65
turn token delta       4810794
session total tokens   5423063
same session           true
```

Authoring 出现一次 `shell_environment_enumeration` telemetry 分类，但没有跨轮 forbidden literal 命中。独立有限真实评价仍为
`needs_improvement`：

```text
listing_empty
listing_boilerplate_not_reduced
novel_high_fidelity_cover_missing
```

v7 和 v8 的共同结论是：对当前 Pixiv benchmark，只在 round 完成后评价会发现问题却无法让模型利用同一 session 修复；因此该
**实验 benchmark** 需要进入 `submit -> Pixiv evaluator -> same-session repair` 循环。这个结论不建立正式流程的通用语义
validator，也不表示上线后应为每个网站手写 oracle。

### 10.11 Progressive CLI v3 与 v9 preflight

Profile：`aichiver-site-ai-progressive-cli-generation-v3`

v3 当时曾把当前 Pixiv 实验的完成门改为（现按 2.15 明确仅限实验，不是正式流程）：

```text
static package contract
-> production prepare/trial/rollback
-> bounded representative real semantic execution
-> failure summary in validation/latest.json
-> same-session repair
-> repeat complete gate
```

真实语义阶段检查实体与稳定身份、正文、作者/标签/系列关系、分页、最高保真媒体、多页完整性、真实观察时间、低冗余保存、
render/readback 和 periodic 价值。完整 evaluator 和站点特异 oracle 始终保留在宿主报告目录；模型只收到当前 attempt 的有界
issue/metric 投影，不含 evaluator 源码、前轮结果或目标 URL。每次评价前后核对 candidate tree 不变。

Round：`pixiv-cli-preflight-v9`

结果：`ready`，约 6.92 秒。已确认：

- 三条配置种子重新通过正式 archive capture，并在此后不保留特殊入口身份；
- 全库 SQL、原 packfile locator 和代理池 CLI 可用；
- Discovery workspace 只有 `.site-ai/config.json`、`DISCOVERY.md`、`GLOBAL_NOTES.md` 和 `bin/site-ai`；
- Authoring bundle 污染审计通过；
- minimal fixture 静态和真实 rollback validation 均成功；
- fresh database、角色、workspace 和 Artifact root 清理成功；
- 每个 Codex exec/resume 固定 5400 秒，其他生成预算为 `None`。

### 10.12 真实 CLI v9：语义门首次进入循环，但 evaluator 运行时不等价

Round：`pixiv-cli-luna-max-v9`

结果：基础设施污染，不能评价最终 candidate 质量。

Discovery 在同一 clean session 中输出 `generate`：

```text
elapsed/usage telemetry total tokens   536,303
tool calls                              29
cross-round literal hits                 0
```

Authoring 随后形成 5 个文件、约 27.4 KB 的 candidate：

```text
usage total tokens                    5,498,679
tool calls                                   53
cross-round literal hits                      0
```

第一次宿主 validation 在动态阶段失败：candidate 的 `trial()` 主动 live fetch，最终得到 `ConnectTimeout`。同 session
repair-1 正确把 trial 改为本地确定性 fixture，在 rollback 内覆盖解析、持久化、分页发现和 render/readback；这一修复证明
当前失败原样反馈与同 session repair 能有效解决真实 lifecycle 问题。

第二次 validation 到达新的真实语义阶段，但 evaluator 的 `EvaluationContext` 当时缺少正式运行时存在的 `ctx.db`，产生：

```text
AttributeError: EvaluationContext has no attribute db
```

该错误属于宿主 evaluator 基础设施缺陷，不是 candidate 质量。模型随后在 repair-2 中为了适配假环境，把数据库索引改为在
`ctx.db` 缺失时跳过；这正是实验不能允许的 evaluator 诱导。宿主终止 repair-3，使 round 以基础设施失败结束。最终：

```text
status                  failed
elapsed_seconds         1745.570853
database/roles cleanup  ready
global notes proposal   unchanged
```

v9 的通用结论：

1. 真实语义门确实能进入同-session repair 循环；
2. lifecycle trial 不应依赖 live target，相关原则已进入批准的通用笔记和 Authoring 文档；
3. evaluator 必须提供生产等价的可信运行时能力，不能迫使 candidate 为测试替身降级；
4. 每次 validation attempt 和 repair 必须增量写入 report，避免后续基础设施错误抹掉前面证据；当前 harness 已修复。

### 10.13 evaluator 运行时等价修复与 v10 preflight

语义 evaluator 现使用当前 round 的真实 PostgreSQL root session，并通过正式 `DatabaseSession` 暴露 rollback-only `ctx.db`。
同时补齐：

```text
http / browser
archive / urls
periodic / frontend
url_blacklist / packages
scratch / store_artifact
stage_fetch_observation / for_apex
```

评价前先执行 candidate `prepare(ctx)`；结束后显式 rollback 并确认 transaction 已关闭。数据库指标只保存操作族、mutation
statement/row count，不保存 SQL 原文或值。原始归档加结构化数据库投影可满足低冗余语义保存，不再强迫 candidate 为 evaluator
额外复制 JSON；小说封面以详情源明确提供的最高可用 URL 为准，不凭路径名字猜测不存在的 original 版本。candidate tree 在评价
前后必须完全一致。

对应 prompt/feedback/evaluator/telemetry 测试共 47 项通过；另以 fresh PostgreSQL 回放 v8 candidate，确认：

```text
candidate unchanged          true
database rollback confirmed  true
database/roles cleanup       ready
semantic issues              保持原结果，不因修复被放宽
```

Round：`pixiv-cli-preflight-v10`

结果：`ready`，约 6.69 秒。重新确认可选种子的正式归档、全库 SQL、原 packfile、代理池 CLI、净化 workspace、Authoring bundle、
静态 contract、真实 prepare/trial/rollback 和 fresh database/role cleanup 全部正常。v10 将是首个使用生产等价 evaluator 的
完整真实 Luna max round。

### 10.14 真实 CLI v10：语义 repair 有效收敛，但 AJAX envelope 判别错误

Round：`pixiv-cli-luna-max-v10`

结果：evaluator 基础设施失败，不能把 attempt-3 的剩余 issue 作为模型质量结论。

Discovery 与 Authoring 均在同一 session 完成，跨轮字面审计为零：

```text
Discovery elapsed            422.125589 秒
Discovery tool calls                  51
Discovery turn tokens           1,247,216
Authoring elapsed           1,491.275401 秒
Authoring tool calls                  53
Authoring turn tokens          6,057,564
首次 candidate             Authoring 约 17 分钟
初始 candidate                     52,740 bytes
```

初始 candidate 的静态与动态 rollback 均通过。semantic attempt-1 正确发现：详情正文、作者、标签、源时间、最高可用媒体和
render/readback 不完整。repair-1 使用 112 次工具调用和约 3,839,736 turn tokens，形成约 75 KB candidate；attempt-2 中：

- 插画/漫画最高保真媒体已抓取；
- archived media 已能通过 render 使用；
- 列表数据库投影和低冗余检查继续通过；
- 剩余 issue 收敛到正文、作者、标签、时间和小说封面。

repair-2 又形成约 78.9 KB candidate，但 attempt-3 的结果与 attempt-2 完全相同。宿主检查 evaluator 后确认：
`_semantic_document()` 对当前 URL 的任意 JSON 都先标记为 `candidate_json_projection`，因此把 Pixiv 原始
`{error, message, body}` AJAX envelope 整体当成语义实体，永远没有读取 `body` 内的正文、作者、标签和时间。模型的 repair-2
实际上已经处理嵌套 JSON，但错误指标不可变化。

宿主终止 repair-3，避免模型继续适配错误 oracle。最终：

```text
status                   failed
elapsed_seconds          4479.833088
validation attempts      3（均已增量保存在 report）
completed repairs        2
database/roles cleanup   ready
global notes proposal    unchanged
```

v10 证明 semantic repair 能真实改善 candidate；同时再次证明 evaluator 的每个语义判据都必须用真实源载荷验证，不能仅靠
字段名或包装形状猜测。repair-2 的 session token counter 出现非单调/零增量，成本计量仍需从 rollout checkpoint 改进。

### 10.15 evaluator v3、reference 净化回归与 v11 preflight

Evaluator profile 升级为：

```text
aichiver-generated-candidate-functional-evaluation-v3
```

当前 URL 的 JSON 选择顺序改为：

1. 显式 package-owned top-level projection；
2. 对具有 `error/message + body` 的 source API transport envelope 解包 `body`；
3. 再考虑其他相关 source API JSON。

对应合成测试和 fresh PostgreSQL 真实回放共 49 项通过。重新回放 v8 后，evaluator 正确读到：

```text
小说正文字符数          3280
详情作者/标签/创建时间   全部存在
插画/漫画原图           存在
小说最高可用 coverUrl   存在
render 正文/媒体引用     存在
candidate unchanged      true
rollback confirmed       true
```

v8 剩余 issue 只剩真实的 `listing_empty` 与 `listing_boilerplate_not_reduced`，证明 v10 的重复详情 issue 来自 evaluator，而非
模型未修复。

`pixiv-cli-preflight-v11` 在模型启动前被 workspace audit 拒绝，因为正式 `docs/script-authoring.md` 直接提到
`local_experiments/site_ai/`。该路径会把实验实现位置带入生产参考，已改写为纯产品状态说明，并明确逐轮实验历史不属于
Authoring agent 输入。

Round：`pixiv-cli-preflight-v11b`

结果：`ready`，约 6.47 秒。Authoring bundle 共 586 个文件、约 4.73 MB，未发现目标站点、代理、实验目录或历史 round 材料；
fresh archive、SQL、packfile、静态、动态 rollback 与数据库清理全部通过。v11 将使用 evaluator v3 重新进行完整 Luna max 实验。

### 10.16 v12 收尾：原生 file spool 隔离完成，动态 validator 的 PostgreSQL 认证待修

日期：2026-08-20。用户要求本轮完成后收尾，不再启动后续实验。因此本节是当前停点；本轮没有调用 LLM，也没有运行
Luna/Terra/Sol 质量成本矩阵。

模型侧能力已从半迁移状态收敛为普通文件 spool：

```text
model CLI
  -> workspace/.site-ai/spool（普通文件，0700）
  -> FileSpoolBroker
  -> RawWireSpoolAdapter（宿主）
  -> 私有 SQL / Proxy Unix broker
```

模型配置只保留 `file_spool_capability`；SQL/Proxy socket、token、数据库 DSN 和真实代理坐标只存在于宿主。宿主 adapter
完整缓存、验证 framed wire，扫描控制面秘密，确认下层 broker idle 后才发布 spool response。spool 的过期请求、残留请求、
TOCTOU、闭合 schema、请求上限和清理语义均已补齐。

新增 no-model 原生隔离 probe 使用真实 round workspace 与 broker，同时做正负控制：

- 宿主先认证调用 SQL `SELECT 1 AS host_probe` 和 Proxy `routes`，并确认真实抓取代理端口及随机 loopback listener 在宿主可达；
- Codex sandbox profile 为零 MCP、零 Unix allowlist，模型等价命令只能通过普通文件 spool 完成 SQL/route；
- sandbox 对真实抓取代理、随机 loopback listener、私有 SQL socket 和私有 Proxy socket 的直连必须全部失败；
- stdout/stderr 对 spool、socket、token、Codex home、临时 profile 和端口等全部坐标做闭合泄漏扫描；报告只保留布尔 seal。

Proxy slow-header cancellation 也已补齐。生产 pinned direct/proxy transport 现在登记其底层 socket；adapter 取消 Unix peer 后，
broker 会主动 shutdown/close 对应 HTTP socket，等待 response headers 的 httpcore read 能立即退出，worker/client/broker 在预算内归零，
不会发布迟到 response。该路径不再依赖跨线程 `httpx.Client.close()` 的非保证行为。

其他本轮修复：

- dynamic 与 semantic candidate execution 共用 Bubblewrap：candidate 只读挂载、`--unshare-all`、最小环境、有界 JSON；
- Replay evaluator 按 `canonical_wire_url` 统一 Unicode/percent-encoded URL 的 fixture 与 archive identity；
- Codex turn metrics 对旧测试/诊断输入缺少 `allowed_unix_sockets` 时闭合为零；
- 所有探针失败均压缩为固定 value-free failure，不把子进程输出反馈给模型。

v12 preflight 简要记录：

| Round | 结果 | 终点 |
|---|---|---|
| `pixiv-cli-preflight-v12` | failed, no model | 原生 probe 对 SQL JSON 多要求了 CLI 不输出的 `rowcount`；断言已修正 |
| `pixiv-cli-preflight-v12b` | failed, no model | 原生 file-spool probe 全部 ready；进入 dynamic validation 后失败 |
| `pixiv-cli-preflight-v12c` | failed, no model | 临时诊断环境变量触发 host boundary fail-closed；未进入 candidate execution |
| `pixiv-cli-preflight-v12d` | failed, no model | 同上，证明不能通过扩展模型等价环境诊断；该方式已撤回 |
| `pixiv-cli-preflight-v12e` | failed, no model | 原生 probe、净化 workspace、Authoring bundle、static contract 均 ready；dynamic DB connect 失败 |

所有 round 的 database、roles、SQL/Proxy broker、file spool、Codex home 和 run root cleanup 均为 `ready`。全局笔记未由模型读取或
修改；sealed baseline 仍为 2629 bytes，SHA-256
`19537810cc432d112c44810aed8f4dcd0ec1f22273bfe59a476f905c903cde25`。没有 candidate、模型消息或站点答案进入后续 workspace。

v12e 使用仅输出异常类型/模块/代码位置、不输出异常消息或坐标的宿主诊断，定位为 SQLAlchemy `OperationalError` at connect；
诊断代码随后已撤回。根因已由系统配置交叉确认：private-network Bubblewrap 为避免共享宿主 TCP network，改用
`/var/run/postgresql` Unix socket；本机 PostgreSQL `pg_hba.conf` 的 `local all all` 使用 `peer`，而 round 数据库登录角色为
随机 `wa_app_*`，candidate 子进程 OS 用户不可能与它相同。密码只对 loopback TCP 的 `scram-sha-256` 规则生效，所以当前
Unix 直连设计必然无法认证。这是实验基础设施失败，不是 candidate 或模型质量失败。

本轮最终验证：

```text
local_experiments/site_ai/tests                         all passed
Codex/prompt/reference/template/SDK/settlement tests    267 passed
compileall                                              passed
git diff --check                                        passed
real LLM invocations                                    0
```

下一次只应从一个问题开始：为 trusted candidate validator 提供宿主托管、round-local、严格收敛的 PostgreSQL wire relay，
把 sandbox 内专用 Unix socket 转发到宿主 `127.0.0.1:5432`，由 PostgreSQL TCP `scram-sha-256` 正常认证。relay 必须有精确路径、
0700/0600 权限、连接/线程上限、取消与 idle/stopped seal、无日志秘密和失败清理测试。不要改为共享宿主 network namespace，
也不要把原生 PostgreSQL peer socket、DSN 或密码暴露给模型。只有 fresh preflight 的 dynamic 与 semantic validation 全部
`ready` 后，才可启动首个 `gpt-5.6-luna + max` 真实生成 round。

### 10.17 v13–v14：PostgreSQL relay、完整 SQL 与全绿真实 preflight

日期：2026-08-20。v13–v14 均只做基础设施和无模型验证，真实 LLM 调用数为 0。

新增 `PostgreSQLWireRelay`：candidate sandbox 连接本轮专用 Unix socket，宿主原样双向转发 PostgreSQL wire 到
`127.0.0.1:5432`，由 PostgreSQL 原生 SCRAM 完成认证。relay 不解析协议、不记录载荷，具有 0700 目录、0600 socket、连接和
worker 上限、主动取消、idle/stopped seal 与完整失败清理测试。dynamic 和 semantic validation 已共用该 relay。

`pixiv-cli-preflight-v13k` 首次证明 relay、dynamic 和 semantic 可以完整运行。随后启动的 `pixiv-cli-luna-max-v13` 在模型调用前
失败，没有形成模型能力证据。继续核对时发现当前分支后来把模型 SQL 收窄成 SELECT-only role，并增加了只读攻击门；这与本文
既定的“受信任 Authoring LLM 使用 round-local 完整 SQL”直接冲突，也降低了真实探索能力。现已恢复为 app role 上的完整、
非 Apex-scoped、单次自包含 SQL；每次调用使用独立连接，模型仍被提示避免无意义修改，但能力层不再人为限制为只读。

同时修正两个真实启动兼容问题：Codex 0.148.0 在匿名临时 home 下输出的固定 PATH-alias warning 现在只按完整形状和本轮路径绑定
后丢弃；复制到 workspace 的 `site-ai` CLI 在导入本地模块前禁用 bytecode，避免 no-model probe 留下 `__pycache__`。

Round：`pixiv-cli-preflight-v14f`

结果：`ready`，约 21.74 秒。已确认：

```text
三条可选种子形成普通归档                 ready
完整 round-local SQL                    ready
原始 packfile locator/read              ready
真实代理池与 live fetch                  ready
Codex 0.148.0 prompt input               ready
净化 Discovery/Authoring workspace      ready
static package contract                  ready
dynamic prepare/trial/rollback           ready
bounded semantic evaluator process       ready
PostgreSQL relay/SCRAM                    ready
pre-model exact boundary                 ready
全部 broker/database/role/run cleanup    ready
real LLM invocations                     0
```

下一轮从该基线直接启动首个真实 `gpt-5.6-luna + max` round；后续优化重心转为模型探索效率、candidate 首次形成时间、语义完成度和
同 session repair 收敛，不再继续扩展与产品目标无关的防护面。

### 10.18 真实 CLI v14：模型完成 Discovery 探索，但终态未被宿主结算

Round：`pixiv-cli-luna-max-v14`

结果：真实 Luna max 已调用，约 312.61 秒后以 `experiment_failure` 结束；Authoring 未启动，没有 candidate，也没有可晋升的
全局笔记提案。运行中观测到约 29 次 command execution，模型使用了当前完整 SQL、原 packfile、live fetch 和公开网络能力；
rollout 对历史报告路径、实验实现路径和已知前轮 round 名的字面命中均为 0。全部 broker、PostgreSQL relay、database/roles、
Codex home 和 run root cleanup 均为 `ready`。

随后使用不调用模型的合成 Discovery 终态运行 `pixiv-cli-branch-v14`，约 20.56 秒完整得到 `complete/skip`，证明当前阶段机、
post-turn workspace audit 和 cleanup 本身能够结算。v14 的未决范围因此收敛到真实 Codex 进程结束后的终态读取、schema/session
校验、turn 安全审计、stderr 分类或报告持久化，不应把该轮记为模型判断质量失败。

下一轮先增加只记录 stage、异常类型和 cause 类型的 value-free turn 诊断，不记录 stderr、模型文本、URL、路径或坐标；定位并
修复后再启动 `pixiv-cli-luna-max-v14b`。修复重心是让真实模型结果可靠结算，而不是增加新的能力限制。

### 10.19 v14b：真实终态审计与 Codex 0.148 runtime cleanup 根因收敛

先增加 `site-ai-value-free-exception-diagnostic-v1`：失败报告只保留异常类型/模块、固定 turn stage、函数名和行号，不保留异常
消息、文件路径、模型文本、URL、数据库值或坐标。`pixiv-cli-preflight-v14g` 在约 51.78 秒发生一次 PostgreSQL admin command
瞬时失败；`pixiv-cli-preflight-v14h` 在约 125.02 秒发生一次无模型 strict-exec canary timeout。两轮 cleanup 均完整，直接重试
对应正控制立即 `ready`，因此不记为生成能力证据。

Round：`pixiv-cli-luna-max-v14b`

真实 Luna max Discovery 运行约 1165.43 秒。已观测 25 次 command execution；已识别的调用以 SQL、live fetch、Python 和小型
shell 检查为主，没有观测到 command failure，历史报告、实验实现和前轮 round 的字面命中为 0。模型进程最终正常结束，但宿主在
`completed_security` 拒绝终态，随后旧 runtime-cache cleanup 又将原始错误包装成 `CliCodexTurnCleanupError`，因此 Authoring
仍未启动，也没有 candidate。

两个可复现根因均为宿主实现过时，而非模型质量：

1. rollout developer bootstrap 合法包含当前匿名 workspace 绝对路径；旧 exact-literal 审计仍在原文本中搜索其禁止祖先
   `run_root`，因此把允许路径内部的祖先子串误记为 `prior_workspace_or_evaluation`。现在 host/prior exact scan 与已有 path detector
   共用 masked code-owned path text；允许路径只遮蔽自身内部祖先，祖先若在其他位置独立出现仍会被检测。
2. Codex 0.148.0 的真实 turn 除旧 `models_cache/.sandbox_migration/installation_id/cache/skills` 外，还生成 pinned-version 的
   goals/logs/memories/queue/state/thread-history SQLite roots及 `thread-writer-locks`。旧五项 golden 在清理前即拒绝这些正常状态。
   当前 0.148 golden 已按精确名称、类型和 mode 扩展为 24 个允许根，仍执行 inode/device、大小、深度、entry 数、quarantine move
   和删除后 absence attestation。

修复后的真实最小实验：

```text
single Luna max terminal          ready
所有 visibility components       passed
固定 native stderr               classified
实际出现 cache roots              12；cleanup passed
private report promotion          4 files ready

turn 1 -> cleanup -> resume       ready
turn 2 session identity           same
turn 2 retained prior word        correct
turn 1 actual cache roots         16；cleanup passed
turn 2 actual cache roots         12；cleanup passed
```

这首次证明当前 Codex 0.148 隔离 home 可以在每个逻辑 turn 后清除非会话 runtime state，同时只保留 rollout session，并可靠恢复同一
模型上下文。相关 visibility、rollout、turn、progressive orchestration 和 Prompt/layout 回归全部通过。下一轮从 fresh preflight
后启动新的 Pixiv Luna max round，评价 Discovery 时间、首次 candidate 时间和最终语义完成度。

### 10.20 v14c–v14d：去除失败尝试与原生重复 warning 的观测误报

`pixiv-cli-preflight-v14i` 约 59.43 秒后再次因无模型 strict-exec canary 的 10 秒启动 timeout 失败；其它 preflight 与 cleanup
均正常。该 canary 的目的只是让 invalid schema 在接触 MCP/model 前失败，当前主机负载下 10 秒产生频繁假阴性，因此启动容忍度
提高到 30 秒，不改变模型 turn 的 5400 秒预算，也不放宽 canary 的输出判据。随后 `pixiv-cli-preflight-v14j` 约 95.13 秒全绿。

Round：`pixiv-cli-luna-max-v14c`

模型约 350.97 秒完成 Discovery，18 次工具调用，总 token 274,624。Prompt、JSONL、rollout、final、stderr、workspace output、
跨轮审计和 10 个实际 runtime cache roots 的清理全部通过；唯一拒绝理由为 `shell_environment_enumeration=1`。同时 telemetry 只见
一个 `set:ok`，证明旧分类器把普通 `set -euo pipefail` 与裸 `set` 环境枚举混为一谈。现在只有裸 `set`、`env/printenv` 和打印型
`export` 才记为环境枚举；shell option 初始化和 `export NAME=value` 不再阻断真实结果。`pixiv-cli-preflight-v14k` 随后约
84.99 秒全绿。

Round：`pixiv-cli-luna-max-v14d`

模型约 571.00 秒完成 Discovery，33 次工具调用，总 token 939,989。所有 model-visible/cross-round 审计和 10 个实际 runtime cache
roots 的清理再次通过，但仍被两个观测误报拒绝：

1. 四个 command execution 本身失败，其中一个命令文本含 `.codex`，旧 telemetry 即使 sandbox 已拒绝，也仅凭尝试文本记为
   `codex_state_path` 并判整轮失败。现在失败命令仍保留 command shape/error telemetry，但不再声称发生 filesystem boundary
   violation；任何实际输出仍由 JSONL/rollout 可见性审计独立检查。
2. stderr 为 810 bytes、return code 0、无 provider/turn failure，符合原生 Node/native 启动链重复输出固定 PATH-alias warning 的
   形状。分类器从“恰好一条”改为“最多四条逐条完整匹配”：每一条都必须绑定本轮 exact `CODEX_HOME`，alias 只能是系统临时根或
   本轮隔离根内路径；任意额外文本、第五条、错误 home 或外部路径仍 fail closed。

相关 telemetry、native probe、turn、rollout 和 visibility 回归全部通过。v14c/v14d 均未进入 Authoring，没有 candidate，也不能
用于评价模型最终脚本质量；它们证明模型终态已生成，而宿主仍在消除旧观测器对正常 CLI 行为的误报。下一轮继续 fresh preflight
后启动 Luna max，目标是不再停在 Discovery 结算层。

### 10.21 v14j–v14l：撤销“初始 URL 等于入口族”的错误解释

在 v14j–v14l 的调试中，宿主一度把三条 Pixiv 初始抓取 URL 错误解释为三个 `entry family`，并增加了
`entry_family_coverage`、逐 URL semantic case、periodic seed coverage 和 `failed_entry_families`。这一解释与产品意图冲突：
这三条 URL 只是为了在模型启动前通过正式流程插入三份真实抓取数据，不具有任何额外业务含义。

因此以下结论明确作废：

- “Discovery 分别覆盖三类入口”不是成功指标；
- 三条 URL 不构成小说、漫画、插画的宿主定义边界；
- candidate 不需要因为这些 URL 存在而逐条路由、抓取、周期提交或通过详情链；
- v14j/v14k/v14l 中按 `family_index=1..3` 解释模型输出的评价不得继续沿用。

以下与该误解无关的基础设施发现和修复继续有效：

- reference、文档和工具的 native 只读覆盖；
- `PYTHONDONTWRITEBYTECODE=1` 与 reference bytecode 污染修复；
- PostgreSQL backend 关闭传播竞态；
- 模型自产命令与真实跨轮输入的审计分离；
- workspace audit 的固定、无值 reason/area 诊断。

当前代码已按正确语义重构：

```text
SiteAITarget.entry_urls       -> seed_urls（允许为空）
public target document        -> 不包含 seed_urls
Discovery schema              -> 仅 action + reason
Discovery / Authoring Prompt  -> 明示已有 URL 不是任务、范围或覆盖义务
validation feedback           -> 删除 failed_entry_families / family_index / seed URL
periodic gate                 -> 检查 apex、候选路由接纳、有界和重复稳定，不检查种子集合
semantic probes               -> 候选周期 URL -> 数据库普通已有证据 -> apex fallback
                               只选择候选实际接纳的有界、多样代表性 URL
```

同时，v14l 最后几次 Black 运行发生在模型最后一次全树枚举之后，工具在 workspace 留下三个二进制缓存文件。现在
`XDG_CACHE_HOME`、Black/Mypy/Ruff/Pip/uv/pre-commit cache、`TMPDIR/TMP/TEMP` 和 `PYTHONPYCACHEPREFIX` 均绑定到
`scratch/`。超时 continuation 可保留同轮 scratch；终态 turn 在完整 visibility 审计后由宿主 symlink-safe 删除，永不进入
candidate、reference 或下一阶段。

Round：`pixiv-cli-luna-max-v14m`

正确语义后的首轮真实 Discovery 使用 187-byte 的纯 `action/reason` schema，约 392.52 秒、40 次工具调用、731,209 total token
增量。模型先查询完整数据库，观察到当前恰好只有三条 capture，再按普通证据读取 packfile；随后自行验证分页、异常路径和代表性
详情 URL。最终结果只有：

```json
{
  "action": "generate",
  "reason": "High value: ... public tag pagination and representative work-detail routes ..."
}
```

终态和模型消息均不含 `seed`、`entry_family`、`family_index`、`coverage`、`supplied entry` 或逐 URL 承诺；全部 model-visible 与
cross-round 审计通过。这是首个真实证据，证明 LLM 已按“普通已有观察”理解三条初始抓取数据，而不是把它们当宿主任务清单。

该 round 未进入 Authoring，原因与模型语义无关：Codex 0.148 新产生了此前 golden 未登记的 `CODEX_HOME/tmp/arg0/` 空临时目录，
cleanup fail closed。宿主用两个全新匿名最小 Luna max turn 复现并确认精确形状：`tmp` 为 0755、唯一子目录 `arg0` 为 0700，
无文件。现已把精确 `tmp` 根加入 0.148 golden（25 roots），仍使用原有同设备、mode、owner、depth、entry/byte bound、inode quarantine
和逐项删除证明；更新后的真实最小 turn 清理了 11 个实际根、13 个条目并返回 `next_turn_ready=true`。

### 10.22 evaluator v6：源原生版本、零写重复检查与增量 watermark（历史记录）

> 以下是 v6 当时的设计和实验记录。当前权威 evaluator mechanics 是文首与 10.25 所述的 v9：`store_response_if_changed`
> 的生产保证仍只限 normalized response bytes 与持久 Capture metadata 相同的 Capture reuse；更广的 Pixiv 状态比较只是一项有界实验，不是通用零写契约。

`pixiv-cli-luna-max-v14p` 在旧 semantic oracle 下进入第 26 次 repair，candidate 膨胀到约 211 KB，仍持续把
`observed_at` 复制到大量嵌套对象，并在多个路径无条件 `store_response`。该轮已停止；对应两个遗留 run root、两套临时
PostgreSQL database 和八个角色均通过现有精确 cleanup helper 删除并验证不存在。该结果不能作为业务完成证据，但清楚暴露了
旧指标把“每次抓取成功”误当成“形成一个新版本”的根本问题。

当前 functional evaluator 升级为：

```text
aichiver-generated-candidate-functional-evaluation-v6
```

新的核心不变量是：

```text
fetch attempt != semantic version
```

具体判据如下：

1. 从真实源证据推导 source-native core：source namespace/kind/ID、作者、标签、正文、源创建/更新时间、series/order、page/media；
   HTML/API envelope、推荐、session/ranking 和无产品价值的 view/like/bookmark/comment counters 不属于默认持久实体。
2. 用排除 observation metadata 的 canonical JSON bytes 计算内容 fingerprint；`observed_at` 变化不改变 fingerprint，
   source-authored field 或 source update marker 变化必须改变 fingerprint。
3. 第一次内容只形成一个 semantic Capture；完全相同的 listing/detail replay 必须为零 Capture、零 Artifact call、零 package DB
   row mutation、零 URL submission，并继续从已有 Capture 离线 render。原 observation time 必须复用，不能追加 `last_seen` 历史。
4. 只改变 engagement counters 的 source response 必须 fingerprint 不变并零写；真实标题/正文/源更新时间变化必须恰好形成一个
   semantic version，随后相同 changed response 再次回放仍为零写。
5. unavailable、重复 unavailable、recovery 分别要求 single transition、zero-write repeat 和 single recovery version；既不能每次
   404 写 tombstone，也不能恢复时重下未变化媒体。
6. listing 增加一个真实 source-shaped ID 时，只能提交新增 ID；不得重提交旧 corpus。新增状态必须是 delta 或紧凑 watermark，
   不能把整页旧 ID 再存一份。同一追加页再次回放必须零提交和零写。
7. semantic storage budget 改为相对 source-authored core，而不是相对原 HTML/API transport；详情允许约 `2 * core + 4096`，
   listing projection ratio 上限从 0.75 收紧到 0.35，并拒绝 observation field 扩散和 volatile counter 保留。

新增 semantic issue code：

```text
listing_unchanged_repersisted
periodic_incremental_discovery_unproven
source_native_storage_unproven
detail_unchanged_repersisted
volatile_only_change_persisted
changed_version_persistence_invalid
changed_version_repeat_repersisted
availability_transition_persistence_invalid
```

平台同时增加最小公共能力：

```python
ArchiveStoreResult(capture: CaptureRef, created: bool)
ctx.archive.store_response_if_changed(response)
```

它在同一 URL/request identity 行锁内比较最新完整 Capture 的规范化 request/response content key、Content-Type、status 和 final URL。
完全相同返回旧 ref、`created=False`，不创建 Capture 或 capture time；变化时只创建一个 Capture。默认 `archive-response` hook 已优先
采用该路径。该 helper 只解决 byte identity，脚本仍必须先推断网站的语义格式并剔除 transport/volatile 字段。

Authoring workspace 不再从空目录开始，而是从 sealed reference 的站点中立 minimal template 复制 `router.py`、`lifecycle.py`、
`site.py`。它只提供可编译公共入口，不含目标 URL、字段或答案；模型仍需完全替换业务逻辑，但可以立刻运行静态/动态检查。
Authoring Prompt 在加入上述版本语义后约 4.5 KB；这只是去重后的观测值，不是目标或门槛。Prompt 不设固定字符、字节或
token 上限：完整、准确、无歧义地覆盖需求优先，之后才删除重复与无决策价值内容。

当前合成回归已证明：source ID append fixture 保留全部旧 identity 且只注入一个新项；正向 stateful handler 可用 delta Capture 推进
watermark，重复追加页零写；volatile-only fixture 不改变正文、作者、标签或源更新时间；conditional archive 对相同 bytes 复用
旧 Capture，对变化 bytes 创建一个新 Capture。

### 10.23 v15b–v16a：首轮 evaluator v6、精确 reference 豁免与可续写终态

`pixiv-cli-luna-max-v15b` 首次把 evaluator v6 用于真实模型候选。Discovery 在一个 turn 内完成；Authoring 也在同一 session 的
一个 turn 内提交约 52 KB 的四文件 candidate。模型已自行找到稳定列表、详情和媒体路径，也尝试了 canonical semantic Capture、
availability transition、render 与 periodic watermark；说明 Prompt 能让模型在没有 Pixiv 特异答案的情况下理解新版本语义。

该轮没有进入 repair，首先暴露的是宿主误报：模型用普通 shell 读取 sealed reference 后，JSONL 与 rollout 中的源码片段
`token = ...` 被通用 credential-assignment heuristic 当作凭据。proxy、DSN、secret、host path 和跨轮值均未泄露。现在宿主在
turn 前从 sealed reference 提取有界、精确的 credential-shaped 源码片段，只对这些完全相等的 occurrence 去除通用名字启发式；
具体 secret signature、Authorization、userinfo、DSN、proxy、host path、exact forbidden literal 和模型自产相似文本仍严格阻断。
相关 JSONL、rollout、workspace 与 mutation provenance 回归均已覆盖。

排除误报后，v15b 的真实 semantic report 仍为 `needs_improvement`，主要通用问题是：周期首轮提交 151 个 URL，超过有界 frontier；
列表和详情仍重复形成版本；source identity、作者、正文、时间、关系与媒体证据没有完整联结；volatile-only change 被持久化；真实更新、
重复更新、不可用与恢复没有形成严格的 single-transition/zero-write 序列；分页 successor 与 terminal stop 也未被证明。该报告只作为
同轮 site-neutral issue code 反馈，具体 URL、字段和 Pixiv 答案没有进入下一轮 Prompt 或 approved notes。

把真实 run 包装进额外 `systemd-run` unit 会改变进程与 cgroup 形状，listener-isolation canary 因而在模型启动前正确拒绝。后续真实
round 改用原 DevSpace cgroup 内的 detached child；90 分钟仍由每个 Codex turn 自身控制，不靠外层服务改变边界。

`pixiv-cli-luna-max-v16a` 已证明第二版候选明显收敛：静态检查和真实 `prepare -> trial -> rollback` 通过，periodic 从 151 个 corpus
重提交收敛为三个稳定 frontier，候选能够取得主要正文并实现更完整的语义状态。其剩余 evaluator 问题集中在语义去重、更新/删除恢复、
关系与媒体真实性，而不是入口 URL 覆盖。该轮随后遇到两个基础设施问题：repair Codex 进程 return code 为 0、session 有效、workspace
有进展，但没有写出严格终态 envelope；紧接着退出后的 runtime cache 仍在短暂变化，cleanup 失败又掩盖了原始分类。

当前通用恢复语义改为：

```text
clean exit + canonical session + no terminal envelope
    -> incomplete turn
    -> 完整 visibility / boundary / cache cleanup 通过
    -> 保留同一 workspace、scratch 和 session，进入下一 continuation

明确 timeout
    -> timeout turn
    -> 使用同一套 clean-resume 条件 continuation

provider/process failure、session 缺失或 cleanup 不可证明
    -> 仍然 fail closed，不续写
```

runtime cache cleanup 只对 `changed during`、`is unavailable`、`became unavailable` 三类明确 post-exit 文件竞态做至多两秒的短轮询；
未知 root、mode/owner/inode/depth/size 越界、symlink、golden 不匹配和永久不可读仍立即失败。报告新增 validation attempt count，便于区分
一次成功与实际发生过 quiescence retry。

实验 README 同时撤销旧的“entry URLs 注入 target context”文字：capture seed 只通过正式 `ArchiveService.capture_url` 形成普通持久
证据；显式 target context 始终只有代码提供的 `apex_domain_id`、`apex_domain` 和 subject。

### 10.24 v16h–v17a：Pixiv benchmark 边界与 Git candidate 版本（历史日志）

> 本节保留旧轮次的实验事实和设计演变。其 v7/v5/v17 标签、旧核心迁移计划和下一轮启动表述均不覆盖文首“当前权威决定”；
> 当前实现以 v9/v7 为准，本次代码变更也没有启动真实模型轮次。

`pixiv-cli-luna-max-v16h` 在旧 `PackageTree` checkpoint 实现下完成 18 次 validation、17 次 Repair，Pixiv benchmark 的 issue 数从
30 降到 12、11、10、8、7，最佳 attempt 一度为 6 项；后续多次 Repair 在 6/7 项之间交换问题。旧 best-tree restore 能拦截部分
退化，但实现同时维护 mutable directory、内存 bytes tree、SHA-256 digest、private snapshot 目录和最终 Git publication，概念和
故障面明显重复。该轮最终因人工停止当前 Codex turn 后的 cleanup attestation 失败结束；模型、broker、run root、数据库和角色均已
精确清理，不把该终止分类为 candidate 质量。

经本轮重新确认：

1. “真实语义质量错误”只属于当前手写 Pixiv benchmark。它是宿主确定性 Python evaluator 的测试结果，不是正式运行时可以普遍
   发现的网站语义，也不进入核心 validation contract；
2. 当前实验不增加第二个 Reviewer LLM，不用另一个模型判断开放式语义质量；
3. 正式通用技术门只包括 package contract、加载、`prepare -> trial -> rollback`、返回类型、事务和可客观执行的不变量；
4. Prompt 不设字符、字节或 token 硬上限。先完整准确满足需求，之后才去重并缩短。

实验 profile 升级为：

```text
aichiver-site-ai-progressive-cli-generation-v7
site-ai-validation-repair-v5
```

`v17` harness 删除自定义 candidate `PackageTree` 版本身份，改为：

```text
model edits candidate/ worktree
-> model turn and descendants settle
-> candidate/job flock
-> git add -A + host-authored Git commit
-> private read-only checkout from exact commit
-> static + prepare/trial/rollback
-> Pixiv-only deterministic benchmark
-> best ref or git reset --hard <best-commit> + git clean
-> final git archive export
```

Git 元数据位于模型不可见的本轮私有 bare repository，`candidate/` 内没有 `.git`。锁只保护 commit/ref/reset 等短状态转换；验证读取
不可变 commit checkout，所以不依赖残留进程遵守协作锁。反馈中的 `evaluated_commit/active_commit/best_commit/rejected_commit`
直接引用 Git OID，不再有自定义 tree digest。新增 Git 后端回归覆盖：相同 worktree 复用同一 commit、best ref、回退与 clean、空树
archive、只读 checkout、执行位、symlink/cache/FIFO/round-local material 拒绝，以及 Git metadata 不进入模型 workspace。

`pixiv-cli-preflight-v17a` 于 2026-08-22 23:13 UTC 运行，18.681551 秒全绿，证明 SQL、packfile、代理池、Codex 0.148 隔离、
静态 contract、真实 rollback、Pixiv benchmark 子进程及数据库/角色/run-root 清理未被 Git 改造破坏；但该 preflight 在
`run_model=False` 的 Discovery 边界返回，尚未真正经过 Authoring candidate 的 commit/ref/reset 路径，因此不能作为 Git 完成证据。

补充 `_candidate_git_preflight` 后，`pixiv-cli-preflight-v17b` 于 2026-08-22 23:23 UTC 运行，21.851443 秒全绿。它真实创建
baseline commit `630e1d9568fd6de8eed7533ba6e01ae0616ae970`，创建其单父变更 commit
`4f9fe36958f92efa4f8089da7faa3e9318768c43`，把 best ref 指回 baseline，执行 `reset --hard` 与 clean，并从 exact commit 创建和
删除只读 checkout；报告确认 Git metadata 不在模型 worktree 中。三条 capture seed 仍只形成普通持久证据，其他技术边界和最终清理
同样全部 `ready`。v17b 是本版权威 Git preflight。

历史记录随后声称从全新数据库、workspace、匿名 `CODEX_HOME` 启动过 `pixiv-cli-luna-max-v17a`；该记录没有继承 v16h candidate、
模型消息或 Pixiv 答案。它是历史日志，不是本次变更的实验启动动作，也不改变当前由外层 operator 控制下一轮启动的决定。

在该实验检查点，正式核心仍有旧 `PackageTree/CandidateStore snapshot` 实现。当时的下一步是先用 v17 真实轮次证明 Git candidate 流程可靠，再把同样的
commit/ref/worktree 结构合入核心，并删除旧链路；Pixiv evaluator 本身不得随之合入。

### 10.25 v17a 结果与 v18 源站存储模型实验

`pixiv-cli-luna-max-v17a` 的 Discovery 正确返回 `generate`，没有把三条初始抓取 URL 解释成入口族。Authoring 自行探索了 Pixiv
listing/detail API、正文、series、pages 和 media，并生成以规范化 JSON Capture 为中心的 package；该候选没有建立自定义业务表。
第一次 Pixiv semantic attempt 到达真实 evaluator，返回 10 项问题，主要是 listing identity、detail 发现、正文、删除恢复、分页和
periodic 增量。随后 10 个修改候选在 dynamic 阶段暴露了宿主侧身份/诊断失配：orchestration 已以 Git commit 为版本身份，某些
dynamic evidence 仍混入 legacy digest 比较，而且子进程只返回没有 candidate-local frame 的通用失败。宿主把该未分类 host failure
错误反馈为 `lifecycle_rollback_failed`，best ref 每次恢复 attempt 1，模型第 11 次 Repair 合理 `refuse`，避免继续无证据盲改。该轮最终
`model_refused_repair`，不能据此判断后续候选业务质量。

当前修正为：

- orchestration、best/restore/export 与 validation identity 一律只比较本次提交的 exact Git `commit`；legacy internal digest 仅可作为
  validator 内部证据，绝不充当 candidate 身份或 model-visible comparison；
- 未能形成 typed candidate-local diagnostic、输出不成结构，或由 dynamic/rollback/worker host orchestration 引起的故障归为
  `host_validation_execution_failure`；
- 此类宿主故障记录当前 attempt 后立即结束 round，不再要求模型 Repair；
- 只有具有 candidate contract、candidate frame 或 Pixiv semantic evidence 的失败才进入同 session Repair。

“零写”边界重新表述如下：

1. 正式 `store_response_if_changed` 的保证仅为同一 request identity 的 normalized response bytes 与持久 Capture metadata 相同才复用旧 Capture；它不证明
   package 的其他持久化路径没有写入，也不把网站语义相同等同于 byte identity。
2. 旧 Pixiv evaluator 通过 Capture/Artifact/URL 计数与常见 DML rowcount 近似判断，不能完整覆盖 writable CTE、DDL、触发器、
   函数/过程或自定义表的等值重写。
3. v9 evaluator 在 `prepare` 后对候选创建的全部有界 public table 取得 exact snapshot：表和列 metadata、nullability、约束
   （PK/UNIQUE/FK 等）、index、完整确定性排序 rows、row count 和 logical bytes；超出实验 table/row/byte bound 或无法可靠读取即
   fail closed。它围绕 identical、volatile-only、changed/repeat、listing append/repeat、unavailable/repeat/recovery 比较快照，并记录
   DML、DDL、writable CTE 和相关 trigger/function SQL 路径。
4. Pixiv 的“无 durable state change”结论以 Capture、Artifact call、URL submission 计数和 exact schema/row snapshot 不变为准。
   观测到的写 SQL 是补充诊断：幂等 UPDATE 可以执行而不改变 rows，反之 schema/row 比较可揭示 DDL 或 trigger 导致的变化。该有界
   逻辑证据仍不能证明外部数据库、绕过 `ctx.db` 的连接、隐藏物理写或 PostgreSQL WAL 层面的绝对零写，因此不是正式流程的普遍定理。

新的 profile 为：

```text
aichiver-site-ai-progressive-cli-generation-v9
site-ai-validation-repair-v7
```

下一轮重点不再只是“把 API JSON 去掉几个字段”，而是检查模型是否从当前轮实际的 source-shaped response 推断出源站的真实持久数据模型：

- 稳定 source identity、authored content、author/tag/series/page/media 的关系和顺序、source publish/update time、availability/version
  state，以及紧凑 listing frontier/watermark；
- 是否以 idempotent `prepare` 建立适当的 package-owned 表、PK/UNIQUE/FK、稳定关系键和有用 index/constraint，或证明同样紧凑且可更新的
  等价结构化表示；完全没有这种证明的候选按“structured storage model unproven”的通用准则报告，而不是因未使用某个特定表名而失败；
- 是否将大型正文和媒体保留在 Capture/Artifact 并用结构化关系引用，避免重复 Artifact bytes、API transport envelope、volatile counters、
  重复 authored text、每次 observation 的扩张和旧 listing identity 的再存；评价使用 source-authored core 的 row/byte amplification，
  不把“单独看每层都不大”误认为高密度；
- 新增一个 source entity 时是否只增加与它相关的局部 rows/bytes，以及 identical、volatile-only、changed/repeat、listing append/repeat、
  unavailable/repeat/recovery 是否保持不变或只发生必要的一次局部状态转换；
- schema 与事实匹配按 source values/relations 的语义判断，不要求 Pixiv 特异表/列名，也不把 evaluator 的 source facts 回传给模型。

这些判据只存在于当前 Pixiv deterministic benchmark；Prompt 只表达跨站的建模与存储原则，不提示 Pixiv 表名、字段名、API 答案或
预期 schema。模型可见 diagnostics 仅含有界布尔、计数和比例，绝不含 source URL、ID、标题、正文、字段名、原始 rows 或 evaluator
答案；本轮不增加第二个 Reviewer LLM。

### 10.26 v18a–v19f：存储后端层级、资源目录与 fresh preflight

`pixiv-cli-luna-max-v18a` 的 Authoring 已主动生成多张 package-owned 表，包含作品、版本、标签、媒体、series edge 和 listing state，
并用 Artifact 保存媒体；说明通用 Prompt 能促使模型从“只存 JSON Capture”转向关系化建模。该轮 attempt 1 因候选 `trial` 失败进入
Repair；attempt 2 的 static 和真实 rollback 已通过，但 Pixiv evaluator 在候选执行后才查询 persisted evidence，候选 SQL 使当前
session 进入失败状态后，宿主查询也失败，最终正确归类为 `host_validation_execution_failure`，没有再请求模型盲修。该结果不能用来
评价候选的存储模型质量。

本轮进一步明确三层存储优先级：

```text
1. package-owned PostgreSQL custom tables
2. Capture/Artifact + compact relational references
3. installed dependencies or structured ctx.resources files
```

第 3 层不是任意文件即可通过。Pixiv evaluator 只对有界、可解释的结构化资源建立模型证据；当前支持只读检查 `ctx.resources` 下的
SQLite table、column、PK/UNIQUE/FK、index 和确定性 rows。不可解释的 blob 只计入 bytes/cost，重复文件计入 redundancy，不能冒充
source-native entity/relation model。`candidate/resources/` 中的运行数据必须由 `candidate/.gitignore` 排除；正式运行使用持久
`ctx.resources`，不可写 immutable package source。

正式核心没有增加“相同数据是否零写”的通用 checker。Pixiv evaluator 保留 replay snapshot 只是辅助发现不必要扩张；semantic best
排序首先比较 backend priority、source fact/relations coverage、schema/index proof 和 storage amplification。主数据库关系表为 rank 1，
Capture/Artifact 混合为 rank 2，结构化 resources 为 rank 3。

fresh preflight 期间依次修复了两个纯宿主问题：`RecordingUrls` 补齐正式 SDK 的 `submit_discovered_html`；代表性 listing 选择不再把
已有 source-shaped persisted listing 之外的 apex 首页强行当作第四个 listing。最终：

```text
round: pixiv-cli-preflight-v19f
profile: aichiver-site-ai-progressive-cli-generation-v10
evaluator: aichiver-generated-candidate-functional-evaluation-v8
feedback: site-ai-validation-repair-v8
model/effort: gpt-5.6-luna / max
elapsed: 23.854851 seconds
status: ready
```

Git baseline/changed commit、best reset、read-only checkout、动态 `prepare -> trial -> rollback`、Pixiv evaluator 子进程、SQL、packfile、
代理池以及 database/role/capability/run-root cleanup 均为 `ready`。下一真实 round 从该状态开始，不继承 v17a/v18a candidate 或模型输出。

### 10.27 storage-model refactor：fresh preflight ready（no model）

本次重构把当前目标收敛为：由单一 Generator LLM 推断目标站自己的 durable entity、identity、relation、version、availability 与
frontier 模型，并自由选择紧凑、可重建的 storage family。关系表是结构化来源的首选，而不是强制 table name 或唯一合格路径；
Capture/Artifact 引用和可解释的 package-owned resource/external representation 仍可证明合格设计。Pixiv evaluator 的 schema/state
snapshots、replay 与 before/after comparison 只保留为该文件内的 bounded experiment evidence，绝不升级为 production zero-write gate。

| Refactor log | Status | Boundary |
|---|---|---|
| `pixiv-preflight-v20-storage` | ready, 23.51s, no model | Fresh unused round. Git/ref/readonly checkout, static validation, `prepare -> trial -> rollback`, deterministic evaluator process, relay/capability checks and database/run-root cleanup all passed. No Luna round started; the operator must still review gates before one is authorized. |

本轮同时修正 v17a 的宿主假循环分类：没有 candidate-local evidence 的 identity、orchestration 或 rollback infrastructure failure
立即 fail closed，不再把 `lifecycle_rollback_failed` 反馈给模型要求反复 Repair。模型可见 feedback 继续只包含有界、site-neutral
booleans/counts/ratios 和高层 issue code；不含 source answer、URL、ID、table/column name、row value 或 raw response。

### 10.28 v19a–v20a：关系模型已出现，动态宿主缓存污染已定位

| Round | 结果 | 产物与结论 |
|---|---|---|
| `pixiv-cli-luna-max-v19a` | 未结算；宿主进程在 Authoring 后意外结束，没有 `report.json` | 留下约 92 KB 的独立候选，主动设计 13 张关系表，覆盖 subject、work/version、author/tag/series、page/media 与 listing frontier，含 10 个 FK、多个 UNIQUE/index，并使用 Artifact。证明通用 Prompt 能让 Luna 自行推断源站实体关系；缺点是表数偏多、作者事实重复、`last_observed_at` 与 delete/reinsert 路径过多。只作为中间样本，不能算通过。 |
| `pixiv-cli-luna-max-v20a` | Discovery/Authoring 正常，Git commit 与 static 通过；dynamic 在候选执行前发生 host failure，未进入 Pixiv semantic evaluator，也未请求模型 Repair | 模型从全新上下文独立生成约 75 KB 候选，将模型收敛为 11 张表：frontier、work/version、author/tag/series、page/media；大型正文和媒体使用 Artifact，表保留身份和引用。相较 v19a 更紧凑，但约 72 KB 集中在单一 `site.py`，维护性仍需优化。该轮不能据 dynamic host failure 判断候选质量。 |
| `pixiv-cli-preflight-v20d` | `ready` | 宿主诊断确认 v20a 的失败来自 `scripts/site_packages/0/__pycache__`，不是候选。实验宿主现于 dynamic 启动前仅删除默认 package 的 `__pycache__`/`.pyc`/`.pyo`，仍保留 package tree 对其他生成残留的严格拒绝；host-only diagnostic 保存异常类型、消息和 traceback，但绝不进入模型反馈。完整 local experiment tests 与相关 production tests 均通过。 |

v20a 的主要正向证据是：模型不需要 Pixiv 特异提示，也能主动探索 detail、novel content、series、pages、media 与 Artifact API，建立
可查询的 source-native 关系模型，并在提交前自行构造 bounded SQLite fixture 验证 schema、更新和离线 render。主要待改进点是代码
集中、schema 仍偏宽，以及部分 observation 字段可能造成无价值更新。

### 10.29 v21a：首次进入存储模型 Repair，随后修正 evaluator 身份偏差

| Attempt | 技术结果 | 产物质量与结论 |
|---|---|---|
| Initial authoring | Git/static/dynamic 全部通过；进入 Pixiv evaluator | Luna 从全新上下文生成约 61 KB、10 张 package-owned 表的候选，覆盖 frontier、work、author/tag/series、page/media 与 Capture/Artifact 引用；相较 v19a/v20a 继续缩小。但首次评价产生约 5,096 行、约 940 KB listing state，且 evaluator 没有发现 detail rows，因此返回 18 项问题。 |
| Repair 1 | dynamic `trial` 回归 | Git best checkpoint 拒绝该 commit 并恢复首个 semantic best，证明真实 Repair 回退链有效，没有在坏版本上继续堆补丁。 |
| Repair 2 | dynamic 重新通过；semantic 问题集合仍为 18 项 | 候选已经提交官方 `/ajax/illust/<id>` 与 `/ajax/novel/<id>` 详情 URL，但 evaluator 当时只识别公开 `/artworks/<id>` 与 `/novel/show.php?id=<id>`；同时 candidate periodic 中的 tag metadata URL 被错误选成第四个 listing probe。继续 Repair 无法解决宿主 oracle 偏差，因此 operator 主动终止 Repair 3。 |

本轮后仅修改 Pixiv-only evaluator：`_target_work_id_from_url` 认可公开详情与官方 AJAX 详情的同一 source identity，同时明确排除
`/pages`、`/content` 等关系子资源；representative listing 只接受真正的 `/tags/<term>/{novels,manga,illustrations}` frontier，排除 tag
metadata、detail 和 apex root。正式 runtime、SDK 和生产 validation 没有增加任何站点语义或 zero-write 检查。

动态 validator 另增加 host-only diagnostic：candidate lifecycle failure 与 host worker failure 都在 round report 侧保留有界异常信息，
但模型反馈仍只有 typed error code 与 candidate-local frames。下一 fresh round 使用：

```text
profile: aichiver-site-ai-progressive-cli-generation-v11
evaluator: aichiver-generated-candidate-functional-evaluation-v9
feedback: site-ai-validation-repair-v8
```

---

## 11. 已获得的通用实验结论

目前已有证据支持：

1. **零 Site-AI MCP 数据面可行。** 模型可以使用普通 exec、SQL、packfile 和网络完成真实探索与脚本编写。
2. **原 packfile 直读可行。** 不需要 Artifact MCP、base64 或逐 Artifact 导出。
3. **初始抓取种子不进 Prompt 可行。** 模型能把数据库和归档中的任意已有观察当作普通证据，自行决定使用或忽略；
   种子集合不得定义产品范围或覆盖义务。
4. **两阶段渐进披露可行。** Discovery 先判断是否生成，Authoring 再按需读取 package contract、SDK、模板和源码。
5. **同 session continuation 可行。** timeout 或完整 clean exit 但缺少终态时，可在边界清理通过后保留同一 workspace/session 续写。
6. **严格终态 JSON 可替代工作流 MCP。** `generate/skip` 与 `submit/refuse` 均可由阶段 schema 结算。
7. **正式通用技术门应保持确定性。** 静态 package contract、加载、精确 SDK 返回值、`prepare -> trial -> rollback`、事务和
   离线 trial 等客观不变量由宿主代码检查，不需要另一个 LLM。
8. **开放式网站语义不是宿主天然可知事实。** 当前 Pixiv evaluator 只是手写 benchmark；它可以测量当前实验，却不能泛化为上线
   流程的通用语义判断，也不得合入正式 runtime。
9. **Git commit 比自定义 candidate tree checkpoint 更直接。** 锁协调短状态转换，commit 提供不可变版本，best ref/reset 提供
   回退，archive 提供导出；无需同时维护内存 bytes tree、另一套 digest 和 snapshot 目录。
10. **基础设施失败必须与 candidate 质量分开。** provider、timeout、cleanup、proxy、权限、数据库 relay 和 evaluator 自身错误都
    不能冒充脚本质量问题。
11. **Prompt 长度只能是结果，不能是门。** 完整、准确、无歧义优先；满足需求后再删除重复和无决策价值文字。

当前主要未证明或未优化的是：

- 新 profile 下模型能否正确推断 Pixiv 的 durable entity/relation/version 模型，并主动设计高效自定义表，而不是继续只存 JSON projection；
- 自定义表在真实 listing/detail 增量、相同回放、volatile-only、真实变化、删除和恢复中的 exact schema/row 行为；
- Git commit 方案在多次真实 semantic Repair、best ref 回退和最终 review 中是否持续稳定；
- 正式核心从旧 `PackageTree/CandidateStore snapshot` 迁移到 Git 后的最小代码形态；
- `skip` 决策质量；
- timeout/continuation 的准确无重叠 token 与成本计量；
- Luna/Terra/Sol 及 effort 组合的质量成本曲线；
- 当前通用 Prompt 和工具说明还能删除多少重复而不损失完成度。

---

## 12. 下一步实验顺序

1. 运行并独立审查新的 Pixiv Luna max 轮次：重点检查模型推断的稳定身份、关系、约束/index、正文/媒体分层、Capture/Artifact 引用、
   `ctx.resources` 方案和增量策略，同时确认 Prompt 没有 Pixiv 特异答案；
2. 以 source fact coverage、关系完整性、schema 约束、存储放大率、重复 bytes 和局部增量成本作为主要排序。Pixiv evaluator 对
   identical、volatile-only 和 repeat 的状态比较只作为辅助诊断，用于发现无意义扩张，不成为正式核心或跨站 acceptance gate；
3. 对比 v17a 的纯 JSON Capture 方案与新轮自定义表方案的 source fact coverage、logical bytes、增量 rows/bytes、render 和可维护性；
4. Pixiv benchmark 发现的问题只用于当前同轮 Repair 和模型/Prompt 比较；不得把 Pixiv URL、字段、oracle 或 diagnostics 写入
   approved notes、正式 contract 或下一站 Prompt；
5. 在正式source cutover epic中复用`packages.git`，新增DB`candidate_commit_oid/current_commit_oid`，切换全部consumer，并删除
   `PackageTree/tree.py`、candidate digest、CandidateStore snapshot、accepted ref、runtime pointer和旧publication/recovery；
6. 将Authoring直接切换为正式数据库完整SQL、原packfile、普通files/network/proxy和严格JSON，并删除旧MCP/tool broker；
7. 增加至少一个合理结果应为`skip`的目标，评价go/no-go；
8. 修复无重叠token/成本计量并比较Luna/Terra/Sol与provider实际支持的effort组合；
9. 删除落败实验实现和兼容层，不保留round-local database或双数据面。

---

## 13. 完成标准

正式通用流程完成必须同时满足：

- 至少一个 `generate` 目标从 Discovery 到 Git candidate commit、静态验证、真实 `prepare -> trial -> rollback` 并进入人工 review；
- 至少一个 `skip` 目标判断合理；
- 被验证、review 和接受的是同一个不可变 Git commit；模型可写 candidate directory 的后续变化不能改变已验证版本；
- best ref/reset能在真实Repair回归后恢复精确commit，且没有永久attempt ref或第二套candidate snapshot；
- 正式核心彻底删除`PackageTree/tree.py`、candidate/tree digest、CandidateStore snapshot、moving accepted ref和runtime pointer；
- 非零package当前revision只由DB`current_commit_oid`表示，Package 0直接随主应用deployment；
- Prompt与workspace没有前轮答案或站点特异评测污染；
- 初始抓取种子只通过真实 capture 形成普通数据，不进入 Prompt、不定义范围、不构成逐项验收；
- subject term来自代码配置；正式数据库应用级完整SQL、原packfile、live fetch和真实代理在正式Authoring中可用；
- 不存在read-only/round-local/disposable Authoring database；文档明确SQL写入不可自动回滚；
- 工具surface已收敛为普通CLI/文件/程序，没有自定义Site-AI MCP或旧tool broker；
- 每轮成本、token、命令、读取 bytes、技术 validation 和失败分类可比较；
- 失败能区分 candidate、contract、provider、站点事实和实验基础设施；
- 胜出设计合入核心，旧候选 snapshot 与落败实验实现未形成长期双栈。

当前 Pixiv benchmark 另有实验接受标准：代表性正文、身份、媒体、分页、增量、版本和 render 指标达到可接受水平；候选优先用
package-owned 自定义表的稳定 keys/relations/indexes 覆盖源事实，也可用 Capture/Artifact 混合或较低优先级的可解释结构化
`ctx.resources` 后端。大型 bytes 不重复，新增实体只增加局部 rows/bytes。相同与 volatile-only replay 的状态比较和 observed write
SQL 仅是辅助诊断，不属于正式流程完成标准，不触发第二个 Reviewer LLM，也不会随 Git candidate 方案合入 runtime。

---

## 14. 关键文件与报告

设计与规范：

```text
docs/site-ai-authoring-cli-progressive-disclosure-plan.md
docs/requirements-and-framework.md
docs/script-authoring.md
```

实验实现：

```text
local_experiments/site_ai/site_ai_cli_runtime.py
local_experiments/site_ai/codex_cli_turn.py
local_experiments/site_ai/candidate_git.py
local_experiments/site_ai/progressive_cli_generation.py
```

实验报告：

```text
.artifacts/site-ai-real-generation/<round>/report.json
.artifacts/site-ai-real-generation/<round>/model/*.jsonl
.artifacts/site-ai-real-generation/<round>/model/*.final.json
.artifacts/site-ai-real-generation/<round>/candidate/
```

`.artifacts/` 和 `local_experiments/` 永远不得进入后续模型工作区。

### 历史补充：v16h 后结论（Git 候选版本与 Pixiv-only 语义评价）

> 以下结论是历史记录；若与文首当前权威决定冲突，以文首为准。

v16h 的最佳候选恢复证明“防止 repair 回归”有价值，但自定义 `PackageTree` checkpoint 与项目已有 Git 发布层重复，造成额外的
捕获、digest、物化、权限和恢复问题。后续 round 改为本轮私有 Git repository：模型只编辑普通 `candidate/`；每次 submit 后，
宿主在独占 job lock 内提交一个 Git commit，再验证该 commit 的只读导出。best/current/attempt 均是 Git ref，恢复和导出使用 Git。

同时收紧 evaluator 定位：所谓“真实语义质量错误”是当前 Pixiv benchmark 的确定性检查结果，只用于本次实验比较与 repair，
不属于正式产品流程。本轮不调用第二个 reviewer LLM，也不设计开放式语义审查层。新一轮继续使用单一 Generator LLM 与当前
Pixiv evaluator，重心仍是检验通用 Prompt、工具和生成脚本能力。

#### 历史记录中的新一轮：`pixiv-cli-luna-max-v17a`

在完整 `local_experiments/site_ai/tests`、无实验级 `PackageTree` 引用检查、Git diff 检查和 fresh preflight 均通过后，
使用 `gpt-5.6-luna + max` 启动该轮。候选版本由本轮私有 Git commit/ref 管理；模型可见 `candidate/` 不含 `.git`；
提交后验证独立只读 commit 导出。Pixiv deterministic semantic evaluator 仍仅用于本轮实验，不调用第二个 LLM。
