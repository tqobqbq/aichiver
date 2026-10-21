# 宿主调用、生成流程与 Prompt 优化决定

2026-10-21 基于当前工作树的只读审查（宿主调用链、生成链、prompt 与工具，以及 10-12 Pixiv 实验和 10-19 全流程报告）。
用户逐项确认后实施；本文是该轮的合同，执行记录写在文末。

## 依据

- 10-19 全流程 17 个生成会话事件跨度 34,769 s，命令执行占 4.8%，`--validate` 占 1.1%：生成侧优化目标是减少模型步数、
  重复上下文和返工，而不是宿主工具速度。
- 同一条运行规则在 prompt、quickstart、script-authoring、runtime contract、设计原则、`sdk_reference._DETAILS`、宿主 docstring
  与 SDK 模块中出现 4–8 次；r09 因深层文档未同步失败；prompt 内部对 `--validate` 的要求互相矛盾。
- 跨 package admission、render 和 frontend.read 走独占 FIFO：对目标 package 形成排空屏障，也是嵌套跨包互等的唯一来源。
- 10-19 的 11 个候选把 0.5–13.7 MB 的站点内容、截图和探测输出提交进包源码，Python 只有 66–126 KB。

## 决定

| 编号 | 内容 | 决定 |
|---|---|---|
| 一.1 | admission、render、frontend.read 不经独占屏障并发执行；periodic 与 frontend action 仍独占 | 做，统一并尽量简洁 |
| 一.2 | 路由只在取得执行位时查一次；revision 只在启动 Cell 时解析 | 做 |
| 一.3 | 删除 Package 0 router 每次调用的黑名单 RPC，拉黑主域由宿主拦截 | 做 |
| 一.4 | frontier、capture request、periodic 共用一个调用失败分类 | 做 |
| 一.5 | SDK `archive.analyzing(response)` 失败作用域 | 不做 |
| 一.6 | 宿主自动记录 selected GET 的 fetch observation | 不做 |
| 一.7 | Cell 空闲时不轮询、scratch 首次使用时创建、配额事务合并语句 | 做；其中配额事务合并经评估未做，见执行记录“未做” |
| 二.1 | 授权队列严格优先级：运行故障修复（package 0 最先）→ 已有候选的返修 → Discovery → 新生成 | 做 |
| 二.2 | 验证失败反馈附上只含包内帧、相对路径、有上限的 traceback | 做 |
| 二.3 | 确实续接 provider 会话时只发增量 prompt | 做 |
| 二.4 | Discovery 输出显式字段，理由保存到任务并传给 Authoring | 做 |
| 二.5 | Package 0 批量诊断按错误签名聚合、有上限 | 做 |
| 二.6 | 单回合超时和同一 commit 重复验证失败也保留工作区供显式续接 | 做 |
| 二.7 | 自动阈值只对 package 0 主域触发；记录首次发现来源主域 | 不做，都不改 |
| 三.1 | prompt 分层、每条规则一个来源；模型输入去掉 script-authoring 与 runtime contract | 做 |
| 三.2 | 修正 prompt 内部矛盾 | 做 |
| 三.3 | 人工指令与不可信证据分开 | 不做 |
| 三.4 | prompt 测试改为结构、文档引用名称真实存在、quickstart 代码可编译 | 做 |
| 四.1 | 候选根目录固定说明文件 `SITE_NOTES.md` 替代多种自由文档 | 做 |
| 四.2 | submit 的 reason 写实际改动、验证与已知缺口 | 做 |
| 四.3 | 结构化验证报告（耗时、trial 期间 SDK 调用计数、失败 traceback），用于修复、LLM 审核与审计 | 部分完成：目前成功报告计数合并 prepare/trial，失败仅有错误与 traceback；见 10-22 修正 |
| 四.4 | trial 夹具优先引用已归档 Capture/Artifact，验证证据写到不提交的证据目录 | 做 |
| 四.5 | GLOBAL_NOTES 维护移出生成回合 | 不做 |

### 附加 apex 绑定

Authoring 的 submit 可以声明附加 apex（`bind_apexes`），在该 job 激活时与 current commit 同一事务生效。

- 主机名按路由同一套 PSL 规则规范化为注册域；拒绝 IP、公共后缀与无效主机名；重复项和本 job 自己的 apex 忽略。refuse/resume、
  package 0 和修复任务不允许附加绑定。
- 提交时宿主按当前状态生成绑定计划并保存在 `llm_jobs.apex_bindings`（唯一的 schema 变更）：不存在则创建并绑定；
  属于 package 0 则改绑；已属于目标包则忽略；已拉黑或该 apex 有进行中的任务则作为验证反馈退回模型。
- 已属于其他非 0 包 Q 时允许迁移，但只能人工批准：含迁移的计划不能被 LLM 审核或免审核接受。激活时停用 Q 上绑定该 apex
  的周期计划，Q 若不再绑定任何 apex 再停用其包级计划；Q 业务表里的数据不迁移也不删除。
- 激活时逐项核对当前状态仍与计划一致；不一致的项跳过并记入 resolution，不让整次激活失败。被绑定 apex 的排队或
  等待依赖的 Discovery 任务随激活结束，并注明由哪个 job 绑定。
- 绑定在 prepare 之后写入（与主 apex 相同），prepare 不能依赖新建 apex 的行。

### 同时修正的问题

改绑后旧包上绑定该 apex 的周期计划仍会被选中、按 unavailable 返回 stale 且不推进；`_DUE` 按 id 只取第一条，
这会挡住所有 id 更大的到期计划。`_DUE` 只选 apex 仍属于计划所在包的计划；任何改绑（含现有 Discovery reuse）
都停用旧包上绑定该 apex 的计划。

## 保留不变

常驻 Cell 与统一 RPC、阶段提交与至少一次语义、exact-commit 验证与 activation prepare、drain、设计原则全文注入、
平台表保护注入、TARGET CONTEXT 编码、GLOBAL_NOTES 现行流程、fetch observation 的显式 SDK 调用与持久化语义、自动阈值策略。

## 执行记录

2026-10-21/22 实施，修改留在工作树，未提交 Git。

### 宿主调用

- `packages/runtime.py`：`_kind()` 按 entry 与函数名区分 read、parallel、exclusive。只读调用不进入 FIFO，可与任何调用并行；
  drain 仍在等待写调用时只读调用可继续使用旧 Cell。路由在取得执行位后读一次，source 只在启动 Cell 时解析，删除 `allow_waiting`。
- Cell 没有调用时监督线程不轮询；`current.scratch()` 首次使用时才创建目录。
- Package 0 router 不再每次调用查询黑名单，删除 `no_fetch_site.py`；路由把黑名单主域视为 unavailable，
  package render 对黑名单主域返回 404。
- `contracts.call_failure()` 统一 frontier、显式请求与 periodic 的失败分类，行为与原实现一致。
- periodic `_DUE` 只选主域仍属于计划所在包的计划；`AuthoringJobRepository._rebind()` 统一黑名单、activation 与附加绑定的改绑，
  停用其他包绑定该主域的计划，原包不再绑定任何主域时停用其包级计划。
- frontend action 名 `read` 在 HTTP 边界拒绝：它保留给 GET 读取入口，否则会按只读入口调度。

### 生成流程

- `jobs._priority()` 实现严格优先级；没有运行故障的人工修复与已有候选的返修同级。
- 验证反馈附包内 traceback 帧（约 4000 字符，路径相对候选根）；activation 失败的返修同样使用。
- 确实续接 provider 会话时发送 `TurnPrompts.resume`（场景说明、终止合同、TARGET CONTEXT）；中断恢复与新会话发送完整 prompt。
- Discovery 输出 action、package_id、apex_id 与理由；理由写入 resolution，并作为 `discovery_reason` 进入同一次运行的 Authoring
  TARGET CONTEXT。重启恰好发生在选包与第一个 Authoring turn 之间时，理由只保留在 resolution。
- Package 0 批次证据按异常类型与最内层帧聚合：最多 10 组、每组 2 个样本、traceback 约 4000 字符，`omitted_groups` 记录省略组数，
  `evidence_query` 读取全部事件。
- 单回合超时，以及同一候选（或同一提交声明）重复出现相同失败时，任务失败并保留工作区，可经 resume 显式续接。

### Prompt 与产物

以下保留 v38 阶段的尺寸测量；当前规则归属与审计格式见文末的 10-22 修正。

- `prompts.py` 重写为固定段落 `PROMPT_SECTIONS`（实验冻结这一映射，取代原 build/repair 两段字符串），profile 为 v38。
  固定部分约 10.4K 字符（原约 21.6K）；含设计原则与平台表的完整生成 prompt 为 17,100 字符（原 28,584）；续接返修为 982 字符。
  Discovery prompt 为 6,124 字符（原 7,075）。quickstart 由 17,777 字符减为 7,359；接口语义逐步移入 SDK 模块 docstring，
  当时 `sdk_reference._DETAILS` 仍保留 types、site、frontend，site 在 v39 才改为读取模块文档。模型输入去掉编写指南与 Runtime 合同。
- 修正 `--validate` 前后矛盾的说法：可用于可运行的检查点或排查 lifecycle 错误，提交不依赖它。
- 非 Package 0 提交必须有 `SITE_NOTES.md`，缺失时以 SubmissionError 返回同一会话；candidate tool 报告该文件是否存在，
  LLM 审核从它开始。submit 理由要求写明改动、验证与已知缺口。
- `PackageRuntime.validate()` 成功时返回 `ValidationReport`（整个验证的耗时与 prepare/trial 合计 SDK 请求计数），记录为会话目录的
  `validation-NN.json`，交给 LLM 审核，`--validate` 也输出。失败反馈记录错误类型、消息与包内 traceback，尚不含耗时和计数。
- `AICHIVER_EVIDENCE_DIR`（会话目录下的 `evidence/`）存放截图与探测输出；trial 夹具优先读取已归档 Capture/Artifact。

### 附加主域绑定

- 终止合同增加 `bind_apexes`（strict schema 必填，非 submit 必须为空，修复与 Package 0 恒为空）；`registrable_apex()` 用路由同一套
  PSL 规则规范化；`apex_binding_plan()` 在提交时规划并排序；`_apply_apex_bindings()` 在 activation 事务中 prepare 之后应用，
  已经属于本包的项直接跳过。
- 与此前对话中提出的设想不同，绑定没有放在 prepare 之前：那样 activation 会在整个 prepare 期间持有这些主域的行锁，
  阻塞它们的 frontier 结算。代价是 prepare 不能使用新建主域的 ID。
- 控制台审核页列出每个绑定及其提交时的来源包。

### 文档

- 需求、架构、运行合同、编写指南、quickstart、运维指南、frontier、隔离矩阵、现状和示例同步。
- 运行合同原有两处冲突：“deadline/cancellation 时若宿主已记录确认的 transport failure，仅结算 fetch，不新增 processing 结果”
  与“已开始脚本的执行超时会结算失败”及会话开始时的代码不一致；已按代码统一为：未开始的期限、取消、drain 与不可用只结算已确认的
  fetch failure，已开始执行后的期限耗尽按处理失败结算。
- 架构文档“共享 Package 0 只暂停出错 apex，修复生成专用 package”与运行合同及代码不符，改为不暂停、按批次原位修复；
  “Package 0 revision 固定为 deployment、workflow 不修改它”改为首次原位修复前为 deployment、workflow 不修改部署目录。

### 未做

- 一.7 中的配额事务合并：把 set_config、advisory lock 与 clock_timestamp 合进一条语句依赖同一语句内的求值顺序；
  只合并两条读查询约省一次本机往返（约 0.1 ms），相对 HTTP 请求可以忽略，并且需要不直观的 JSON 聚合写法。

### 测试

- 新增或改写：只读入口与写调用并行、跨 package admission 不互等（在旧调度下两项都失败）、路由与 source 各读一次、
  黑名单 render 404、终止合同、prompt 结构（英文重复句检查、引用的 SDK 函数与环境变量真实存在、quickstart 代码可编译）、
  包内 traceback 帧、提交检查与严格优先级、执行器增量 prompt、附加绑定（PostgreSQL）、周期计划改绑保护、批次分组与 action 名。
- 修复会话开始时已经失效的测试，失效原因是工作树中当时已有的未提交改动：
  - `crawl/frontier/test_fetch_failure.py`：调用已改为 async 的 `fetch_url_hook` 却没有 await，钩子从未执行。改为 await 后按阶段
    提交与“已开始执行后超时即处理失败”更新期望，并重写 ack 丢失用例，使只有成功阶段丢失 COMMIT 回执。
  - `test_app.py`：假 authoring 缺少 executor；测试库未 bootstrap，路由因而把 Package 0 判为 unavailable。
  - `infra/test_http.py`：客户端改用 `iter_raw()` 后，mock 响应必须以 stream 构造。
  - `local_experiments/site_ai/test_server.py`：patch 已不存在的 `factory.ApexBlacklist`。
  - 未修：归档的 `local_experiments/site_ai/pixiv/test_r04_storage_diagnostics.py` 引用已删除的
    `ensure_default_site_ai_package`，不在 testpaths 内。

## 2026-10-22 单一来源与审计修正

本次修正三.1 的规则归属和附加绑定的文档表述；不改变绑定行为，也不改写已归档实验的冻结输入或结论。

- profile 升为 v39。站点范围、探索与验收、修复偏好、GLOBAL_NOTES 内容要求统一在
  `scripts/site_packages/knowledge/script-design-principles.md` 维护，生成和修复继续全文注入；Discovery 读取同一文件。
  从原 prompt 迁入原则的要求保留其含义，重复的规则正文删除。
  初始化 GLOBAL_NOTES 删除与原则和流程重复的要求，保留关于源契约、覆盖证明、物理去重和组合验证的补充经验。
- prompt 保留任务、访问边界、交付格式与终止协议；quickstart 保留操作顺序、命令和示例。
  `--api site` 从 SDK 模块文档读取入口与并发语义；新增 `--api lifecycle` 描述生命周期入口，事务语义统一引用 `--api db`。
  Package 0 与 LLM 审核按原则引用适用要求，不再另写一套修复偏好。
- 文档中的“拒绝重复项和本域”更正为与实现、现有测试一致的“忽略”；跨包迁移仍须人工审核。
- `prompt-NN-PHASE.md` 保存恢复所需的完整上下文。`request-NN-AA.json` 在每次实际调用适配器前保存最终 prompt、
  schema、配置、workspace、continuation/fork_from、场景及上下文文件引用，并标明 full/delta；同一 turn 的 fallback 各有独立记录。
  `events.jsonl` 的 `llm_request_prepared` 关联该文件。该记录证明交给适配器的请求内容，不代表 provider 已成功接收。
  恢复仍由 `session.json` 和完整 prompt 驱动，不以增量请求替代恢复上下文。
  实验工具复制审计资料时同时归档 request 文件，运行目录清理后仍保留实际请求。
- 更正验证计数的文档与审核说明：当前计数覆盖 prepare 和 trial 的整个生命周期，失败报告尚无耗时与计数；
  不将其称为 trial 独立计数或覆盖证明。上文四.3 的完整报告目标仍待后续实现。
- prompt 测试检查原则全文注入、分层及引用的 SDK 接口、环境变量真实存在，并覆盖设计原则、Discovery 与 quickstart。
  删除“相同英文句子去重即可证明规则唯一来源”的测试；语义归属以本次源文审查为依据。

本次验证：以下命令 **835 项全部通过**，包括完整上下文与实际请求对照、续接增量、新会话与 fallback、
中断恢复，以及冻结输入和请求文件的归档。未运行真实 LLM 生成实验，未据此宣称生成质量或模型步数已经改善。

```bash
rtk proxy pytest tests/unit/authoring tests/unit/site_package_sdk \
  local_experiments/site_ai/test_round_inputs.py local_experiments/site_ai/pixiv/test_run_round.py \
  -o addopts='-p no:nengo --strict-markers --import-mode=importlib' -q
```
