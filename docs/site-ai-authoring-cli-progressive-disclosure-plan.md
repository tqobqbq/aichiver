# Site-AI Authoring：全库信任、CLI、原始 Packfile 与渐进式披露

> 状态：主线三候选目标架构与真实模型实验日志  
> 最近更新：2026-08-19 03:35 JST（实验报告内部时间主要使用 UTC）

本文统一定义主线三“针对网站由真实 LLM 生成确定性脚本”的需求原则、候选架构、实验方法和当前进展。
项目尚未投入生产，不保留历史兼容层。实验实现只进入 `local_experiments/site_ai/`；只有经真实模型、真实网站、
真实数据和权威 validation 验证有效的通用设计，才合入 `src/aichiver/`、`src/aichiver_site_package_sdk/` 和 `scripts/`。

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

### 2.3 显式全库信任

Authoring LLM 是受信任操作者，不建立 Apex 数据保密边界：

- SQL 不按当前 Apex 强制裁剪；
- packfile 不做 range projection、零填充或按 Artifact 授权；
- 模型可以读取所有物理区间；
- 当前 round-local 数据库允许完整 SQL 能力；
- packfile 只读是为了避免误修改持久归档，不是保密机制。

生产环境若为稳定性、备份或可重复性选择数据库快照、事务或只读挂载，这属于运行正确性措施，不得被描述成防止模型
看到其他数据的安全边界。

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

MCP 只在与宿主核心状态机存在不可替代的同步价值时保留。当前首选基线为**零自定义 MCP**；单一
`workflow_transition` MCP 仅作为实验对照。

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

---

## 3. 候选目标架构

```text
真实入口归档
    |
    v
Discovery / Decide
    |  generate
    v
Authoring
    |  submit
    v
Host static + prepare/trial/rollback
    |  failure                | success
    v                         v
Repair (same session)      Human review
    |                         |
    +---------- submit -------+
```

### 3.1 入口数据必须先进入真实流程

入口 URL 不复制到 Prompt。宿主先通过正式 archive capture 流程形成真实事实：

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

`subject_term` 必须从主题配置文件读取并由代码拼接；不得针对当前站点手工写 Prompt。

### 3.2 Discovery 工作区

初始工作区只包含：

```text
.site-ai/config.json
DISCOVERY.md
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

当前实验收敛为：

```text
site-ai sql
site-ai routes
site-ai fetch
site-ai info
```

#### `site-ai sql`

执行完整 SQL，支持 `jsonl/json/tsv` 输出。当前 round-local 数据库不是 Apex-scoped，也不是只读权限模型。
提供 convenience view 只是减少 token，不是权限边界。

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
- 不复制入口 URL；
- 不包含前轮结果或调试结论；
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
- 当前实验代理种子；
- 入口 URL；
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

### 7.3 质量评价

通过 contract 只是最低门槛。还要以有限预算执行代表性 URL，评价：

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

- 复制当前 `models_cache.json`，使隔离 CLI 正确认识 Luna/Terra/Sol 能力；
- 只复制 `.env` 中批准的 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY`；
- 不复制 sessions、history、memory、skills、plugins、hooks、rules、logs 或用户指令；
- 每次 Codex 进程后恢复宿主生成的安全 `config.toml`，避免 CLI 写回运行时 convenience 字段阻断同 session resume；
- permission profile 可显式开放 direct network 和原 Artifact root 的只读路径；
- 当前实验通过显式参数启用全库信任；胜出后正式 Authoring 流程也必须显式采用该模式，而不是依赖默认值猜测。

相关代码与测试当前位于重构后的：

```text
src/aichiver/site_ai/authoring/agents/codex/turn.py
tests/unit/site_ai/authoring/agents/codex/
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

- 三个入口先经过真实 archive capture；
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
- 未发现入口 URL、代理种子、历史 round、`.artifacts/` 或 `local_experiments/`；
- 三个正式归档 Artifact 均可按 file/offset/size 直接读取；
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
- 从数据库发现真实入口；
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
真实入口归档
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

---

## 11. 已获得的通用实验结论

目前已有证据支持：

1. **零 Site-AI MCP 数据面可行。** 模型可以使用普通 exec、SQL、packfile 和网络完成真实探索与脚本编写。
2. **原 packfile 直读可行。** 不需要 Artifact MCP、base64 或逐 Artifact 导出。
3. **入口 URL 不进 Prompt 可行。** 模型能从真实数据库和归档关系自行发现入口。
4. **两阶段渐进披露可行。** Discovery 能在不知道 package contract 的情况下决定 `generate`，随后再读取契约完成脚本。
5. **同 session 多阶段和时间片 resume 可行。** v5 从 Discovery 到第 4 个 Authoring slice 始终保持同一 session。
6. **严格终态 JSON 可替代工作流 MCP。** `generate` 和 `submit` 均由阶段 schema 可靠结算。
7. **宿主技术闭环已 work。** v5 一次通过静态及真实 `prepare -> trial -> rollback`，无需 repair。
8. **Discovery 阶段职责表达有效。** v4/v5 相比 v3 显著减少调用和 token，同时决定保持一致。
9. **可恢复时间片优于一个不可结算的超长回合。** v4 在单个 900 秒 Authoring 中无终态；v5 保留同一 workspace/session，
   最终形成并提交 candidate。
10. **基础设施失败必须与质量失败分开。** observer timeout、provider catalog、proxy 环境、config writeback、token 计量和
    telemetry path 分类都不应被误记为模型脚本质量。

当前主要未证明或未优化的是：

- v5 candidate 的业务语义质量是否真正达到项目意图；
- 有限真实执行后的实体、正文、媒体、关系、分页、时间、render 和去冗余完整性；
- periodic 判断及实现是否合理；
- Authoring 前两片约 10 分钟没有 candidate 的成本是否必要；
- 空 candidate、预置 minimal template、reference 导航和时间片参数的最优组合；
- timeout slice 的准确 token 增量和全流程总成本；
- CLI 方案相对单 workflow MCP 或旧多 MCP 的最终质量/成本优势；
- `skip` 决策质量；
- Luna/Terra/Sol 及 effort 组合的质量成本曲线。

---

## 12. 下一步实验顺序

1. 独立审查 `pixiv-cli-luna-max-v5/candidate`，不能把模型的提交理由当作宿主质量结论；
2. 使用有限预算运行代表性入口和后续 URL，检查数据库、Artifact、媒体、关系、分页、时间、render 和 periodic；
3. 将发现的问题归类为 contract、通用流程、工具表达、模型规划或站点事实；只把通用结论反馈到下一版，不写 Pixiv 答案；
4. 从 v5 JSONL 量化前两片为什么没有 candidate，并对比以下通用变量：
   - 空 candidate vs 预置 minimal template；
   - `AUTHORING.md` 导航精简；
   - reference 全量可见但增加高效索引；
   - 首片尽早形成最小完整 tree 的表达；
   - 时间片长度与 continuation 表达；
5. 修复 timeout slice token 恢复、allowed read roots 审计分类和逐阶段 checkpoint report；
6. 增加至少一个合理结果应为 `skip` 的目标，评价 go/no-go；
7. 对比：
   - 旧多 MCP；
   - 零 MCP + CLI + final JSON；
   - 单 `workflow_transition` MCP + CLI；
8. 完整流程和语义质量达标后，再比较 Luna/Terra/Sol 与 `low/medium/high/xhigh/max/ultra` 的受支持组合；
9. 选定胜者后，将通用 CLI、阶段机和披露结构合入核心，并删除落败的 MCP、summary parser、base64 body 路径和兼容层。

---

## 13. 完成标准

本方案只有同时满足以下条件才可宣告完成：

- 至少一个 `generate` 目标完成全流程并进入人工 review；
- 至少一个 `skip` 目标判断合理；
- exact candidate 通过静态和动态 rollback validation；
- 真实有限预算执行证明主要数据和媒体完整、低冗余、可读、可更新；
- Prompt 与 workspace 没有前轮答案或站点特异评测污染；
- 入口 URL 只来自真实持久数据；
- subject term 来自配置文件；
- 全库 SQL、原 packfile 和 live fetch 能力在正式流程中可用；
- 工具 surface 已收敛，没有可以被 SQL/文件/普通程序替代的冗余 MCP；
- 每轮成本、token、命令、读取 bytes、validation 和质量都有可比较报告；
- 失败原因能明确归类为模型质量、站点事实、contract、provider 或实验基础设施；
- 胜出设计已合入核心，落败实验实现未形成长期双栈。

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
