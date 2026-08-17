# Site-AI 真实生成历史实验日志

> 历史实验记录：本文逐轮保留当时的工具、prompt/guide版本和validation行为，只用于解释旧benchmark
> 结果，不是当前package契约或实现计划。fresh入口、Git、validation、审核和默认零持久化以
> `docs/requirements-and-framework.md` 与 `docs/site-ai-package-storage-simplification-plan.md` 为准。
> 不得从本文恢复N.py/codec配对、固定尝试次数、manifest、trial schema或旧package状态。

本文持续记录基于当前实现的真实 LLM 调试轮次正文，当前正文从 r100 开始；r14–r99 及更早的冻结评测
过程只在 Git 历史中保留，不再维护单独正文。

共同边界：每轮使用 fresh 隔离的评测数据库、artifact、candidate 和 CLI home；只把 approved 跨站点
知识输入模型，candidate 与本日志均不输入后续生成；代理只经匿名代理池暴露；单轮固定 model/effort，
不使用第二个 LLM judge，不 promotion。

## r100 fresh Sol/max: fast refusal after broad-discovery ambiguity

- `r100-preflight` 达到 `ready` 且未调用模型；`pool:auto` 对真实入口返回 HTTP 200。reference 为 325 files / 4,401,732 bytes、
  SHA-256 `0f79ac5accb45e23632a585bf872b8b18ad0dc29c9b5dff7216b93069878783a`，approved knowledge SHA-256 为
  `b820caf31aedf46657d55bcd672c7ca6c338bb8dbdfbe4bbd1fb64833e18763e`，harness SHA-256 为
  `dedb03946cc0a9a486ff28a4fcb063d603a7bdfd7c7552b8cae158d6b7a43e8e`；run 的 receipt 与 reference binding 均为 `verified`。
- fresh r100 使用真实 `gpt-5.6-sol/max`，正常返回而未再发生 provider stall。单次 model call 为 41 tools、30 exec、6 failures，
  1,413,142 total tokens 与 120,086 uncached input+output；model elapsed 578.423 秒、report elapsed 587.022576 秒。usage 完整且
  未耗尽 160 tools / 2,400 秒 / 12,000,000 total / 1,000,000 uncached 的任一预算。
- 权威终态为 report `status=complete`、workflow `refused`、`candidate_outcome=refused_no_candidate`。`validate_candidate` 为 0；
  closure v2 保持 `state=open`，capability 结束后 `lifetime_state=sealed`。没有 sealed candidate，动态审查为 **BLOCKED**，不得
  accept、activate、publish 或 promote，也不能写成“候选动态验证失败”。
- 前 35 次调用中有 24 次 guide/reference、4 次 candidate mutation，仅 3 次真实 live fetch。seq 36–39 的四次 live fetch 与
  seq 40 的 knowledge read 均在 dispatch 前被 `authoring_stage_closure_required` 拒绝；seq 41 patch 成功后，模型以 detail/media
  shape 尚未证明且误认为已进入 one-mutation closure 为由主动 refuse。它在 count 41、约 24% wall 时不可能收到 60% 的
  `authoring_stage_notice`，因此这是模型可见阶段命名/说明歧义和临界批处理反馈延迟，不是 broker 并发旁路，也没有证据要求提高 model/effort。
- 四路审计分别为：业务 **REJECT**；安全/泄漏 **GO**；receipt、binding、usage、cleanup 与证据完整性 **GO**；动态候选门 **BLOCKED**。
  数据库 cleanup 为 `ready`，candidate knowledge 为 0 topic / 0 bytes 且未晋升；prompt/rollout/combined leakage audit 检查
  382,018 chars、0 violation。固定 SHA-256：preflight report `898e25f523cfe670ec4bdaa4b1485437e894d8f258877f69aa8c7e01327f2587`，
  r100 report `c8bba254913542850e772b8cb8bd4acaf51f913b02513689b26cd7b9f99edaff`，decision
  `e9209e4174da2e52f9c531eb6fb19ba982858ad5dc0b875b44f5fb4c9159cb89`，candidate-knowledge manifest
  `12a69a18f68f5bef00d094f672aa74ffc85d0a63a2b273bf3bc3a8f18a53d1ad`。

## v47 distinct broad-discovery boundary

- 通用 prompt profile 已升为 `site-ai-agent-fresh-v47`。fresh count envelope 仍为 `min(round_limit, 100)`，count 阶段改为
  20/40/50/65/80%，wall 阶段保持 20/35/50/70/80%；60% notice、8/10 cadence、validation/repair/terminal 状态机和
  300/600 秒 watchdog 均未改。这样只为 broad discovery 增加最多 5 个 count tickets，仍由 35% wall 限制昂贵慢请求。
- 原模型可见 `closure_required` 已改为 `broad_discovery_closed`，审计 reason 同步为
  `authoring_stage_broad_discovery_closed`。动态响应明确它只关闭 broad discovery，不关闭 authoring、不限制普通 candidate mutation，
  targeted guide/reference 与 draft/codec 仍可继续；只有显式 `authoring_stage_notice` response field 才启动最终一次 mutation 规则。
- prompt 先要求证明 live entry/pagination/detail/media shape，再为一个具体缺口读取 guide/reference；live/stored/notes/knowledge 必须在
  count 40% 或 wall 35% 前完成。嵌套 MCP/`Promise.all` 子项逐项准入和计费，临近边界必须串行，因为一个拒绝不会取消已提交 siblings。
  这些规则均为跨站通用流程信息，没有加入目标特异提取提示。
- Codex/Claude fresh prompt 为 8,588 / 8,532 chars，fresh hint 为 1,690 / 1,670 chars；validation prompt 仍为 3,905 / 3,884 chars。
  目标、主题、代理坐标、轮次、模型/effort、运行产物与 host path 扩展扫描均零命中。两路最终独立复审均为 **GO**；关键回归现在用
  ticket 36–40 的真实 broad tool 证明全部 dispatch，ticket 41 精确关闭，能够区分旧 35% 实现。
- 最新稳定树门禁：`tests/unit/test_site_ai_*.py` 收集 2,479 项并运行到 100%、exit 0；Codex 0.147 permission integration 1 项通过；
  bytecode 输出重定向到源码树外的 `compileall`、全工作树 `git diff --check` 均 exit 0。测试产生的 24 个、collect-only 复核产生的
  21 个 `__pycache__` 目录及临时 compile tree 已按精确路径删除，复扫 `src/scripts/tests/migrations` 的 `__pycache__`、pyc、pyo 为零。
  本节只证明 v47 代码基线；下一轮仍必须创建新的 exact-source preflight receipt，不能复用 r100 receipt。

## r101 model-before-startup failure and bounded runtime retry

- `r101-preflight` 达到 `ready` 且未调用模型；`pool:auto` 对真实入口返回 HTTP 200。reference 为 325 files / 4,402,180 bytes、
  SHA-256 `12cfb74c49e996f9e901e2a99a66ff1b56574c050124ccd38a9c172d8308a31a`，approved knowledge SHA-256 为
  `b820caf31aedf46657d55bcd672c7ca6c338bb8dbdfbe4bbd1fb64833e18763e`，harness SHA-256 为
  `dedb03946cc0a9a486ff28a4fcb063d603a7bdfd7c7552b8cae158d6b7a43e8e`；preflight report SHA-256 为
  `a2b30359112ba48a93f4c41725c776824b86b82b53c551893df75afcd8a57b88`。
- r101 run 在任何模型调用前由 runtime composition fail closed：`uses_real_llm=false`，顶层为固定脱敏的
  `ProductionRuntimeDependencyError`，直接内部分类为 `InvocationStartupUnavailable`。默认 package 0 child 在 control hello 前以
  `exit_nonzero` 退出；父端尚未发送 database/helper capability，也未 load/import candidate source，更未执行 `prepare`、`trial` 或
  candidate hook。因此本轮没有 token 消耗、candidate、review 或动态业务结论，不能归因于模型能力或 v47 prompt。
- 失败路径的 broker、transaction、child 与 cgroup cleanup 均已证明完成，database cleanup 为 `ready`，临时数据库与四角色均不存在；否则
  异常树应包含 cleanup/settlement/`ExecutionBoundaryUnknown` 并可能 poison quarantine。随后两个无模型诊断 preflight
  `r101-runtime-a`、`r101-runtime-b` 均为 `ready`，支持一次性 launcher/exec/host-resource 瞬态而非确定性配置或源码故障。
  r101 receipt 仍为 pending，且下述代码变更使其无论如何不得复用。
- `_preflight_execution_boundary()` 现在只重跑 `validate_lifecycle()`：首次且仅首次直接异常满足精确
  `type(exc) is InvocationStartupUnavailable`、同时共享 quarantine 尚未 poisoned 时，无 sleep 重试一次。limits、restricted-role
  transaction、package-0 snapshot resolution、execution、snapshot、gate backend 与 quarantine 均不重建；第二次任意失败、异常子类、
  `ExceptionGroup`/cleanup failure、`InvocationFailed`、`IsolationUnavailable` 或 poisoned boundary 全部立即 fail closed，并继续映射为
  固定、value-free 的生产依赖错误。
- 新增回归覆盖首次失败后成功、连续两次启动失败、validate 内 poison、grouped cleanup、其他平台/候选失败、精确类型和第二次异类失败。
  runtime dependencies / execution boundary / runtime composition 聚焦 147 项通过，独立复审为 **GO**；最新完整
  `tests/unit/test_site_ai_*.py` 收集 2,487 项并运行到 100%、exit 0，Codex permission integration 1 项和源码树外
  `compileall` 均通过。下一真实轮次必须在最终稳定树上创建全新的 `r102-preflight` exact-source receipt。

## r102 fresh Sol/max: v47 works, but final authoring runway remains too short

- `r102-preflight` 在 7.084640 秒内达到 `ready` 且未调用模型；`pool:auto` 一次真实入口请求返回 HTTP 200。reference 为
  325 files / 4,402,684 bytes、SHA-256 `9e872d1adec67ccef49905fd592de080503a16e2e1b6312d87ce0d52bb63196e`，
  manifest SHA-256 为 `306afd639fb8359fd50284d20911f65149eb7caf092cff93486c52569c853ffe`；approved knowledge 仍为
  2 files / 3,179 bytes、SHA-256 `b820caf31aedf46657d55bcd672c7ca6c338bb8dbdfbe4bbd1fb64833e18763e`，无 forbidden hit。
  preflight report/receipt SHA-256 为 `256538eb7d2e3d0a2436e53e56fa90c1cfa5c949256dbde5947195606a12727a`，harness
  SHA-256 为 `dedb03946cc0a9a486ff28a4fcb063d603a7bdfd7c7552b8cae158d6b7a43e8e`；run receipt 与 reference binding 均为 `verified`。
- fresh r102 使用真实 `gpt-5.6-sol/max`，没有重现 r101 的模型前启动故障。单次 model call 共 67 tools、46 exec、17 tool failures，
  3,794,772 total tokens 与 235,860 uncached input+output；model elapsed 1,429.183 秒、round wall 1,431.714 秒、report elapsed
  1,439.336488 秒。usage 完整，`exhausted=false`、`stop_reason=null`，仍余 93 tools、114 exec、8,205,228 total tokens、
  764,140 uncached tokens 和约 968 秒 wall，不是模型或任一预算上限导致终止。
- 权威终态仍为 report `status=complete`、workflow `refused`、`candidate_outcome=refused_no_candidate`。67 个 authoring event 中
  50 成功、17 失败；14 次为阶段策略拒绝，实际参数/工具失败只有 3 次。`validate_candidate` 为 0，closure 保持
  `state=open, events=[]`，没有 sealed candidate、static validation、review 或动态执行，因此业务为 **REJECT**、动态候选门为
  **BLOCKED**，不得写成“候选动态验证失败”。
- v47 的定向修复本身有效：seq 1–20 已完成 17 次 live fetch，之后又在 seq 28–35 完成 8 次；seq 41 收到
  `broad_discovery_closed` 后，模型仍于 seq 43、52–59 多次修改候选，没有再把 discovery closure 误解为 final-mutation。
  失败发生在收尾：seq 60 patch cardinality conflict；确定性的首次 count notice 在成功 seq 61 注入，seq 61–64 为 bounded draft reads，
  seq 65 的 aggregate read 超限；seq 66 corrected read 与 seq 67 patch 已被 65% count validation gate 拒绝，模型随后在已知未完成时正确拒绝。
- r102 同时暴露两个通用控制错误：prompt 写成未定义的 `Envelope=min(round,100)`，而真实上下文字段是
  `tool_call_limit=160`；并且 cadence 与 broad gate 同时成立时，broker 先返回 broad closure，声称 targeted guide/reference 可用，
  下一次 guide 却立即被 `progress_required` 拒绝。notice 在 seq 61 后到 65% gate 只有 4 个普通 ticket，无法可靠吸收已提交 siblings 和一次
  CAS/read-limit 恢复；继续提高 model/effort 不能根治这些流程问题。
- 安全/防泄漏审计为 **GO**：组合 prompt 11,339 chars、完整 model-visible 898,201 chars / 5 sources、canonical rollout
  response items 886,862 chars / 4 sources 均为 0 violation，filesystem boundary violation 为 0。host logger 中的完整 tool traceback
  未进入模型面；模型只收到二次 scrub 且经中央 leakage gate 的错误 payload。外部 skills、用户 instructions/hooks/plugins、历史产物、
  真实代理坐标和 host path 均未注入；Web Search 与只读 Apps 保持可用。
- receipt/reference/knowledge/usage/audit/cleanup 证据审计为 **GO**。candidate knowledge 为 0 topic / 0 bytes、无自动晋升；数据库 cleanup
  为 `ready`，临时数据库与四角色现场计数均为 0。固定 SHA-256：r102 report
  `803cac352c7ae6eb2358cd1879c97b168072482bad89421af443202a21421188`，decision
  `917c203bcb71924227c505769bd824e9839a6a6b9f896bdbef36d5b4bd67e6df`，candidate-knowledge manifest
  `3710ef41ca470dff177bb6e55ef9600dd4d3b6b7ed86a248e1a2f360c1206bb1`。

## v48 explicit count base and bounded closing runway

- 通用 profile 已升为 `site-ai-agent-fresh-v48`。fresh count 阶段现在为 20/40/50/70/80%，wall 阶段仍为
  20/35/50/70/80%，notice 仍为 60%，8/10 cadence、40% discovery、50% finish、80% terminal 以及 validation repair 状态机均未改。
  只为 50% 后已经限制为 bounded candidate I/O/static validation 的本地收尾段增加 5 个 tickets，不扩大 live、stored、notes、knowledge、
  guide 或 reference 的昂贵窗口。
- prompt 直接说明 count base 是真实字段 `min(tool_call_limit,100)`，失败调用同样计数；`Promise.all` 子调用分别收费、siblings 不共享结果、
  拒绝不会取消其他 sibling，阶段边界/cadence 与 stage error 后必须串行。count/wall 70% 统一关闭编辑并要求 validate/refuse，避免模型按
  160-call 总预算误算软边界。
- broker 在 cadence 与 broad closure 同时命中时优先返回 `progress_required`；成功 mutation 重置 cadence 后，下一次 broad tool 才返回
  `broad_discovery_closed`，因此每个错误都给出当前真正可执行的恢复动作。`authoring_stage_notice` 现在是 payload 第一字段，文案首先要求串行；
  main prompt、fresh tool hint 与动态 notice 全部统一为“at most one mutation”，不再由 hint 强迫完整候选做一次无必要修改。
- 回归精确覆盖：ticket 70 仍允许 draft I/O、71 才进入 validation；最小 12-call envelope 在 ticket 8 发 notice、ticket 9 才关闭；
  r102 后缀在 seq 65 aggregate error 后允许 66 corrected read、67 changed patch、68 validation；旧 65% 实现会在 seq 66 直接失败。
  gate 叠加、并发 reservation、audit projection、一次 repair/revalidation 和 terminal 旁路均有测试。
- Codex/Claude prompt 为 8,588 / 8,532 chars，fresh hint 为 1,699 / 1,679 chars；全模型可见 prompt/guide/hint/tool schema 对
  目标站点、主题、轮次、代理、模型名和 host path 扫描零命中。prompt 与 stage 两路独立复审最终均为 **GO**。
- 最新稳定树 `tests/unit/test_site_ai_*.py` 收集 2,490 项并运行到 100%、exit 0；Codex permission integration 1 项、源码树外
  `compileall` 和全工作树 `git diff --check` 均通过。下一轮必须创建全新的 exact-source preflight receipt；继续使用同一 Sol/max 隔离
  验证 v48 流程变量，在首次得到可动态审查候选前不启动模型矩阵。

## r103 fresh Sol/max: unqualified live evidence and opaque fetch failures

- `r103-preflight` 在 7.691931 秒内达到 `ready`、未调用模型；`pool:auto` 一次 HTTP 200。run 对 model/effort、四项预算、harness、
  reference 与 approved knowledge 的 receipt binding 均为 `verified`。reference 为 325 files / 4,402,727 bytes，aggregate SHA-256
  `70d48a7a22642a5dee7191098194c2f72dc8c68083da64b4fad2782c54d3411d`，manifest SHA-256
  `bf0e48f546e19549e6fa29275f8f4173ff0d7405a1da6c1712fdd6349ebbffd6`；approved knowledge 仍为 2 files / 3,179 bytes，SHA-256
  `b820caf31aedf46657d55bcd672c7ca6c338bb8dbdfbe4bbd1fb64833e18763e`。
- 真实 `gpt-5.6-sol/max` run 在 61 个 completed tools、50 exec、3,686,022 total tokens、230,534 uncached input+output、
  1,327.377 秒 model elapsed / 1,329.314 秒 round wall 后主动结束；仍余 99 tools、110 exec、8,313,978 total tokens、769,466
  uncached tokens 和约 1,071 秒 wall，`usage_complete=true`、`exhausted=false`、`stop_reason=null`。因此不能归因为总预算或模型档位不足。
- 权威终态为 report `status=complete`、workflow `refused`、`candidate_outcome=refused_no_candidate`；0 次
  `validate_candidate`，closure `state=open, events=[]`。sealed decision 说明：`Discovery closed before novel primary-content and visual
  media byte responses were qualified, so static validation cannot establish a reliable complete slice.` 没有 candidate，业务为 **REJECT**、
  动态候选门为 **BLOCKED**，不得运行 review wrapper 或写成“动态验证失败”。
- v48 已闭合 r102 的收尾窗口问题：seq 22 即建立首稿，只有一次 `draft_required`、没有 `progress_required`；seq 41 的
  `broad_discovery_closed` 后仍继续 guide/reference/draft，并在 seq 61 成功 patch。seq 61 同时首次收到 60% notice，但 validation gate 尚未
  到达；模型因已知非静态证据缺口而直接拒绝，不是 broker terminal。notice 把非终结预警写成 `starts final-mutation`，且未说明 carrier call
  是否计入后续 mutation allowance，仍应在下一通用 profile 消歧；但只改 notice 不会补齐缺失的 live evidence。
- 30 次 `fetch_live_url` 中 17 次 `ok`、11 次仅封存为粗粒度 `tool_error`，另有一次 `draft_required` 和一次
  `broad_discovery_closed`。允许读取的 host-owned value-free audit 无法再区分这些失败属于 new URL 还是 response-handle continuation，也无法
  区分参数/handle、target policy/DNS、route、rate limit、transport、HTTP non-success、visibility 或 internal；preflight 200 和 17 次成功只排除
  持续性代理/网络全坏。连续失败形态疑似限流，但不是封存证据，不能据此先开放 post-discovery fetch 或加入站点特异提示。
- 下一轮前的最小通用改动应把已 scrub、已通过中央 leakage gate、实际交付模型的外层 fetch payload 映射成 host-only 封闭低基数分类，并
  记录无值的 new-URL/handle 调用模式；未知形状统一 other。不得投影 URL、HTTP 状态值、参数、route token/endpoint、异常名/message、正文、
  header、hash、offset 或 traceback。取得分类后再决定是否需要一个命名 gap、串行 2–3 次的 transient recovery lane；现在不改阶段阈值。
- 安全/防泄漏审计为 **GO**：prompt 11,349 chars、canonical rollout 770,896 chars / 4 sources、组合 model-visible 782,245 chars /
  5 sources、filesystem boundary 均为 0 violation。外部 plugins/user hooks/instructions/skills 与继承 MCP 均未注入；Web Search 与只读 Apps
  保持可用；模型仅见 `direct`、`pool:auto`、`pool:<20hex>`。candidate knowledge 为 0 topic / 0 bytes、无自动晋升；数据库与四角色现场
  计数均为 0。固定 SHA-256：preflight receipt/report
  `f9fef7c587fb06d0620ee4643c34d5aa79da84b440b6660217680760ee49641a`，r103 report
  `f61b1dc0cd03b8a157d4f589b6d472efb5e2b0935418ed397b1f32e2b968f8f3`，decision
  `8a6aed000a7ecce96711eb1b4f1a7f893c1f7670d4c21f660891e71d147f19ba`，candidate-knowledge manifest
  `4f821db1ffae166e9543e6581cb3d0665c95e956065a1205dfb603ac3ed9ab72`。

## v49 before r104: unambiguous finish notice and value-free live failure audit

- fresh profile 升为 `site-ai-agent-fresh-v49`。main prompt、fresh hint 与 broker 共享同一 notice policy：carrier call 已完成且不消耗
  后续 allowance，notice 非 terminal，模型仍可做最多一次进一步 atomic mutation；只有确认且无法由该 mutation 安全闭合的非静态 blocker
  才允许 validation 前拒绝。seq 61 carrier 后 seq 62 mutation、seq 63 validation 的回归通过；两路独立复审为 **GO**。
- Codex/Claude fresh prompt 为 8,599 / 8,543 chars，fresh hint 为 1,690 / 1,670 chars；11 个 guide 合计 26,832 chars、
  单篇最大 6,454。全 fresh/validation prompt、六类 hint、guide 与 29 个 tool schema 对目标站点、主题、代理坐标、历史轮次/产物、模型档位、
  host path 及外部 skills/plugins/memories/user instructions 扫描零命中。fresh authoring 继续保留 live Web Search 与只读 Apps。
- `fetch_live_url` schema 现在表达 URL/response handle 恰好一个、`body_query`/`body_queries` 互斥；同 apex URL 要串行，rate limit 后按
  `retry_after_seconds` 做其他工作而不并发重试 sibling。captured response 的 `body_bytes` 与 `body_sha256` 统一绑定同一字节观察，并返回
  `body_sha256_basis`、`body_observation`、`body_text_available`；binary/未知 MIME 或严格 charset 解码失败只保留 `bytes_only` 元数据，不缓存、
  不返回 replacement text、chunk/query/handle。真实 PNG bytes 内含模拟 secret 后穿过中央 model-visibility executor 的组合回归通过。
- host-only tool audit 升为 `webarchiver-authoring-tool-audit-v3`，aggregate report 为
  `webarchiver-authoring-tool-audit-report-v3`。event 只新增固定 `operation=generic|live_url_request|live_response_handle|live_invalid`；
  已 scrub 且通过中央 leakage gate 的 fetch 失败映射为封闭低基数 reason，未知形状统一 `live_fetch_other_error`，不保存 URL、status 原值、
  参数、route、异常值、正文、header、hash、offset 或 traceback。
- producer ledger 与 consumer projector 共用严格 operation/outcome contract；stage direct 集合成为 broker 与 projector 的单一来源，patch conflict
  reason 只允许 `patch_draft_files`，live reason 与 URL/handle/invalid shape 精确绑定，boolean sequence 被两侧拒绝。完整 reason/tool/operation
  枚举均至少有一个真实可达组合，两路独立 strict review 最终均为 **GO**。
- 最新稳定树 58 个 `tests/unit/test_site_ai_*.py` 共收集 2,644 项并运行到 100%、exit 0；strict audit 两目标文件 300 项通过，
  Codex permission integration 1 项通过且未 skip。源码树外 `compileall`、tracked 与相关 untracked whitespace 门禁均通过；清理后
  `src/scripts/tests` 内 `__pycache__` 与 pyc/pyo 均为 0。
- r104 继续使用同一 `gpt-5.6-sol/max` 与 r103 的四项预算，只隔离验证 v49 流程变量；preflight 后冻结源码。先按 sequence 统计
  `operation + reason_code`，只有封存分类证明 transient/rate-limit，才考虑一个命名 gap、串行最多 2–3 次的 post-discovery recovery lane；
  当前不改阶段阈值，也不启动 Luna/Terra/model-effort 矩阵。

## r104 fresh Sol/max: validated draft blocked by rollout visibility gate

- `r104-preflight` 在 8.082881 秒内达到 `ready`、未调用模型；24/24 MCP surface 精确，`pool:auto` 一次 HTTP 200，instruction/skill
  isolation、数据库与四角色 cleanup 全部通过。run 的 exact-source receipt binding 为 `verified`，model/effort、四项预算及 harness SHA-256
  `5bdbe93062802ee9ea9651f6840bed62707c9731a79c255f87d6bd65e7cbe725` 均与 preflight 一致。
- 真实 Codex turn 已 `turn.completed` 且 CLI return code 为 0；封存 supervisor audit 记录 45 exec、4,184,821 total tokens、228,341
  uncached input+output、约 1,593.9 秒，stream budget 为 `within_budget`、`progress_timed_out=false`。因此不是工具、token、exec 或 wall
  预算耗尽。顶层 report 中 token/exec 为 0、`usage_complete=false`、`model_call_metrics_unavailable` 与 `exhausted=true` 是 ProviderFailure 后
  未接纳 provider metrics 的保守终态，不能当作真实用量。
- host-owned authoring usage 完整：attempted/accepted/completed 均为 57，48 次成功、9 次失败，0 rejected、0 in-flight、0 response-delivery
  failure。封存 v3 audit 的 57 个事件分布为：URL request 7 ok、2 `progress_required`、2 `broad_discovery_closed`、1 HTTP non-2xx；
  response-handle 6 ok、1 invalid arguments；generic 35 ok、2 invalid arguments、1 tool error。没有证据支持把失败解释成 rate limit 或 transient。
- v49 控制流在本轮得到正向证据：seq 41–42 的 `progress_required` 后 seq 43 继续 mutation，seq 44–45 的
  `broad_discovery_closed` 后仍继续 reference/draft mutation，seq 57 `validate_candidate` 成功，closure 为
  `first_validation_succeeded`。但 Codex 完成后，host 的 rollout model-visible audit 检出 4 个
  `credential_or_connection_string` 策略命中并 fail-closed，agent 将其上卷为 `ProviderFailure`；顶层 audit aggregate 因 metrics 未接纳而
  `complete=false`、空 events/closures，不能把该空表解释成“未 validate”。
- 权威终态是 `status=failed`、`candidate_outcome=failed_no_candidate`、workflow `failed`；没有 candidate、decision 或动态 review，业务门为
  **BLOCKED / 未评价**，不是 REJECT，也不能评价 Pixiv 覆盖和脚本质量。禁止读取原始 rollout，因此无法判断 4 个命中是真实凭据/连接串、
  模型自造样例或误报，也不能推断输入曾泄漏；只能确认 output 与 candidate 均未交付。完整 release safety 为 **NO-GO (fail-closed)**。
- reference snapshot 仍为 325 files / 4,416,802 bytes、aggregate SHA-256
  `42e341e8f533286962c2183fe114992d9d6789133d9bbbde266c7baa3390cc15`，但因 provider 结果未交付，run 的 model binding 标为
  `ReferenceSnapshotAttestationFailed`，真实模型 exact-source use 未闭证。approved knowledge 保持 2 files / 3,179 bytes、runtime binding
  `verified`；candidate knowledge 为 0 topic / 0 bytes。数据库及 owner/app/data/control 四角色独立复核均无残留；没有 candidate/decision 文件，
  `src/scripts/tests` 的 `__pycache__`、pyc、pyo 均为 0。
- 固定 SHA-256：preflight report/receipt
  `f4b6a81dfc4c3581627ab614aa689fbc44bf7d081e21c240fb8b3cebe0c57a7b`，r104 report
  `f6de9716ae8f32501b06910e27b4816c4fa17ecbd7efe28c4a8ddbf9fab2dcdd`，sealed supervisor audit
  `46d602881cbb1d39cfdccba526c7c22bd66fc934b141b8bf47f8633656b0758e`，candidate-knowledge manifest
  `34365f4362d121362dc556319ac1c4e3b1d54193e7202cf8cadabd2558e94d1d`。
- 按用户要求，本轮在此总结收尾；不启动 r105、post-discovery recovery 改造或 Luna/Terra/Sol model-effort 矩阵。

## v51/v108/v29 before r105: time-only generation and clean-room closure

- 首轮固定为 `gpt-5.6-luna/max`。一次逻辑 Codex CLI turn 只有 5,400 秒总时限；其内部 retry/resume 共用同一绝对 deadline。
  validation revision 是继续同一 session 的新 turn，重新获得 5,400 秒。tool、exec、token、progress/idle、stage/cadence、revision 次数与
  audit capacity 均不再作为停止预算；preflight/run 的 `requested_limits` 只允许 `{"timeout_seconds":5400}`。
- 通用 prompt/guide/reference 收敛为 `site-ai-agent-fresh-v51` / `site-ai-generation-guide-v108` /
  `webarchiver-site-ai-production-source-snapshot-v29`。Codex base prompt 为 8,112 chars，本轮代码拼接目标上下文后为 8,506 chars；29 个工具定义中
  21 个为直接 authoring 路由。入口与主题只由代码拥有的结构化 context 注入；固定 prompt、guide、工具 schema 与 approved knowledge 保持站点无关，
  并用 evidence、guide、approved knowledge、clean-room source 的按需读取做渐进披露。
- 模型被要求探索站点并以稳定身份、正文/主媒体、关系、实际抓取时间、分页/checkpoint 与失败原子性为证据，去除可重建页面噪音和重复 raw
  payload，同时评估主动周期发现新增信息的价值。全局知识继续采用 frozen approved snapshot + 本轮 candidate + 人工 promotion；invocation 开始时
  seal candidate baseline，结束时缺失或不匹配即 fail-closed，未批准候选绝不进入下一次 generation input。
- 真实代理坐标只存在于 host proxy pool；模型仅能看到 `direct`、`pool:auto` 或 opaque route ID。匿名 `CODEX_HOME` 只继承所选 provider transport
  与认证，实验只覆盖 model/effort。v29 签名物理树保留 MCP runtime import closure，但模型 list/search/read 隐藏 generation/supervision/broker/
  visibility/preflight 内部实现及 `SOURCE_SNAPSHOT.json`。
- output provenance 已收紧为只有当前 exec 绑定且成功完成的 host recorder tool event 才能证明 model-authored source；metadata/result/raw call 继续
  strict audit。`allowed_literals` 只豁免已验证的 code-owned 绝对路径之 host/prior-path 检测，不能遮蔽 proxy、DSN、Authorization、credential、
  secret 或 exact forbidden marker；direct value、canonical rollout 与 CLI JSONL canary 全部通过。
- 运行前回归已收口：关键门禁、完整 `tests/unit/test_site_ai_*.py`、实际执行且未 skip 的 Codex permission integration、509 个 Python 文件的
  源码树外编译和全工作树 `git diff --check` 均通过。测试暴露的 knowledge baseline、validation 旧次数断言、draft argument recovery 文案及
  runtime dependency 夹具均按 production fail-closed 语义修正。candidate knowledge 与 r105 残留为空，源码树缓存已清理。
- 下一步只基于这份冻结源码创建新的 `r105-preflight` exact-source receipt；receipt 完整绑定 Luna/max、time-only 5,400 秒、最终 harness、reference
  与 approved knowledge digest 且为 `ready` 后，才启动真实 r105。

## r105 fresh Luna/max: SQL syntax repair was stopped by stale repeat identity

- `r105-preflight` 达到 `ready` 且未调用模型；`pool:auto` 对真实入口返回 HTTP 200。receipt 精确绑定
  `gpt-5.6-luna/max`、唯一 `timeout_seconds=5400`、harness SHA-256
  `4970e47e19f87c0d6e79917ae15cc4d18f61f050c68bce028e3b36534a6eb80b`、reference v29 SHA-256
  `1d90a47e55c60d05be790200c700cfdcd1bb2aa7b8e88a56724c0f409f918ca4` 与 approved knowledge SHA-256
  `d6e2cbf1ff4977f4516650b033de78252e82429d9a7220c4acf9eb73177798f4`；preflight report SHA-256 为
  `d7179b87bfbba18c91653bd6d054e2d3cdef49a7e2ed593e16c1cfc169cf4e01`。
- 真实 r105 使用 `gpt-5.6-luna/max`。8 次 generation invocation 共 175 tools、142 exec、7,441,935 total tokens、
  770,831 uncached input+output 与 2,576.835104 秒 model elapsed；round/report elapsed 为 2,614.383102 秒。
  telemetry 完整，执行只受每个逻辑 Codex turn 的 5,400 秒 deadline 约束，没有 tool、exec、token、revision 或 idle/progress 停止预算。
- 权威终态为 report `status=failed`、workflow `failed`、`candidate_outcome=failed_with_audited_draft`；job 仍在 validating，
  review 为 null。失败链包含 PostgreSQL `SyntaxError` / SQLSTATE `42601`，候选相对调用链定位到持久化 history 的路径。模型已进行多次
  动态修订，但旧 repeat gate 只用 validation feedback fingerprint 判重；即使 candidate digest 已改变，仍把相同错误类别误判为无进展并抛出
  `RepeatedValidationFailure`。这是宿主修订状态识别缺陷，不是 Luna/max 质量或 90 分钟时限不足的证据。
- 留存候选为 4 files / 45,933 bytes、SHA-256
  `e90dbfa3771138861add1ba0f176e071e1a591bec983f2b52db4a4c3a7c25759`。r105 生成时尚未把 visibility attestation 持久绑定到 report，
  因而不得直接读取、执行或事后补签该 draft；后续新增的 failed-draft capability 必须对 r105 fail closed。
- database cleanup 为 `ready`，临时数据库及 owner/app/data/control 四角色均不存在；candidate knowledge 为 0 topic / 0 bytes、无自动晋升，
  approved knowledge runtime binding 与 reference model binding 均为 `verified`。r105 report SHA-256 为
  `062da9fe1cedc41766398f9c2ab7304775379c61aa5597483cbaa8d51c2031db`。

## v53/v109/v31 after r105: digest-bound repair and auditable clean-room closure

- 通用 prompt/guide/reference 升为 `site-ai-agent-fresh-v53` / `site-ai-generation-guide-v109` /
  `webarchiver-site-ai-production-source-snapshot-v31`。prompt 保持站点无关、outcome-first 与按需渐进披露；validation repair 只围绕 bounded
  summary 和 implicated candidate symbols。reference 的每次 list/search/read 都绑定 expected snapshot SHA-256，并继续隐藏 host-only
  generation/supervision/broker/visibility/preflight/review 实现。
- validation repeat identity 改为 `(candidate_digest, validation_feedback_fingerprint)`：候选 digest 改变即可继续修订，只有精确状态
  cycle/no-progress 才停止；READY 且零 candidate delta 时允许一次明确 NoOp repair，provider/infrastructure failure 不消费修订状态。
  PostgreSQL feedback 只投影固定 `origin/error_kind/sqlstate/call_index` 与可选 `server_statement_position`，不暴露 SQL、参数、值、表列名、
  DSN、路径或原始异常。
- outer validation revisions 复用同一匿名 runtime、AgentRun 与 CLI session，每次 invocation 重建 broker、usage binding、supervisor 和 handoff。
  job/claim/apex/package/workspace/candidate/reference/provider/model/effort/session 与 host-process-only authoring context 均精确绑定并 fail closed。
  session 和匿名 `CODEX_HOME` 分项、始终尝试且可重试清理；primary 与 cleanup failure 同时保留，ContextVar 始终 reset。
- resumed-session usage 在 outer invocation 前封存 cumulative baseline，只报告本轮 delta；内部 retry/resume 不重置。缺失、负值或非单调 usage
  标为 accounting incomplete；usage/audit 由唯一 `generation_invocation_id` 绑定，不再复用 stable run ID。
- Codex Apps 在 feature 和 config 两层关闭，tool guard 也拒绝所有 `mcp__codex_apps__*`，即使标注 read-only/open-world；clean room 只保留
  Web Search 与 `mcp__webarchiver__*`。prompt、reference、tool policy 和 metrics 均无 Apps 路由。真实代理坐标仍只在 host pool 中；模型只见
  `direct`、`pool:auto` 或 opaque route ID。
- failed draft 只有在 `failed_with_audited_draft`、database cleanup ready 且同一不可变 `PackageTree` 的 digest/file count/bytes visibility
  attestation 精确一致时，才可由无 command/subprocess/network 的新 capability 做 `list/read`。r105 缺少该 attestation，CLI canary 已在
  admission 阶段 exit 2，未读取或执行 candidate，也不得事后补签。
- 最终冻结前门禁全部通过：完整 Site-AI unit `2894 passed`，Codex permission integration `1 passed`；源码树外 compileall 覆盖 516 个项目
  Python 文件，全工作树 `git diff --check` 通过；清理后 `src/scripts/tests/migrations` 中 `__pycache__`、pyc、pyo 均为 0。下一步仅创建全新
  r106 exact-source preflight，核验 Luna/max、唯一 5,400 秒限制、匿名生产认证/provider transport、Apps disabled、代理 HTTP 200、reference/
  knowledge/runtime source binding 后冻结运行。

## r106 fresh Luna/max: audited refusal with a substantial but rejectable draft

- `r106-preflight` 在 7.534664 秒内达到 `ready`、未调用模型；唯一 generation limit 为 `timeout_seconds=5400`，Apps/skills clean-room、
  24/24 MCP surface、数据库与四角色 cleanup 均 ready，`pool:auto` 一次 HTTP 200。reference v31 与 approved knowledge runtime binding 通过；
  preflight report SHA-256 为 `532c2fa774ef7f7fd3f1ed5c927e03716f2127c8f310bd5ad4fc09f06ac95d59`。
- r106 使用 `gpt-5.6-luna/max`，3 个逻辑 Codex turn / generation invocation 共 121 tools、74 exec、9,175,503 total tokens、
  898,767 uncached tokens、2,034.208144 秒 model elapsed，round elapsed 2,053.019866 秒；telemetry 完整且未接近单 turn 5,400 秒 deadline。
  权威终态为 report `status=failed`、workflow `refused`、`candidate_outcome=refused_with_audited_draft`，不是 provider/time/visibility failure。
- 留存 draft 为 4 files / 87,051 bytes、digest `986ac18298c39b5f7b292bf79d996180934b127ea850584da27260975a5f6db1`；visibility
  attestation 精确绑定 digest/count/bytes，4 个 model-authored sources / 87,051 chars 为 0 violation。refusal 发生在 invocation 3；前两个 invocation
  均已通过静态 contract 与 visibility，但没有进入 frozen `prepare→trial`，所以动态行为未评价。数据库和四角色 cleanup ready；r106 report
  SHA-256 为 `d71f0cebc4cea335f1fe902a7f4b8486cfa740ef0c408a8237ac5f958c0286aa`。
- 独立、host-only 的 refused-draft v1 capability 只接纳 r106 的 exact bug-bound envelope，逐操作复核 report 与 immutable tree，仅提供 `list/read`
  及最多 20,000 bytes 的安全切片；无 command/subprocess/network/DB/write。原 failed/awaiting-review 门禁未放宽，r105 继续 exit 2；该模块也从
  模型可读 reference 排除。通过该入口完成四文件只读审查，未直接访问、导入或执行 candidate。
- 静态业务结论为 **REJECT / 可修复**。草稿确有三入口、小说正文、作者/标签/有限系列关系、observed time、分页与 page/entity/media checkpoint、
  媒体 MIME/signature/artifact 和日周期 plan；但多-fetch seed 轮转错误、全失败 retry 计数会随事务回滚、媒体作品被错误要求非空 caption、小说媒体
  完全遗漏、周期扫描只探首页而会漏掉跨页新增、只选 regular/首个媒体、关系不闭合及 artifact orphan 风险均阻止生产接受。
- 运行中 4 次 exact-match patch conflict 占全部 tool calls 的 3.31%；现有 schema、错误 recovery 和 guide 已明确要求重读/新 digest/禁止原样重试，
  report 又未封存逐事件序列，因此没有证据支持膨胀主 prompt。r106 也未持久安全 refusal reason 或 per-invocation closure/tool audit，不能从获准证据
  证明模型拒绝原因；只可推测它意识到覆盖或实测仍不可靠。
- 顶层 failed 的直接宿主缺陷是 refused settlement 先删 candidate-knowledge scope，finalizer 才审查，必然得到 `invocation baseline is unavailable`。
  现改为 cleanup 前 capture exact receipt，成功才删除；失败保留 scope 并 fail closed，finalizer 幂等复用。r106 已删 scope 不得事后恢复或补签，
  approved knowledge 仍只有通用 index，本轮无自动 promotion。
- post-r106 保持 fresh prompt v53 不变，guide/reference 升为 v110/v32。guide 只补 kind-specific completeness（media-first 可无 caption）、最高可行
  保真 rendition、changed newest page 扫到已知旧边界/verified terminal 三条通用原则，并压缩重复后总长 27,049 chars。time-only report v2 为每个 outer
  invocation 封存 ordinal/disposition、usage delta、固定 tool/closure/delivery 字段；不持久 raw/参数/路径/URL/digest/session/prompt/异常，畸形或溢出仅标
  incomplete 且不成为预算。Luna/max 已用高成本仍有核心语义劣化，下一轮提升为 `gpt-5.6-terra/max`，继续唯一 5,400 秒限制。

## r107 fresh Terra/max: dynamically exercised candidate rejected at review

- r107 使用 `gpt-5.6-terra/max`，13 次 generation invocation / logical turn 共 226 tools、137 exec、14,556,242 total tokens、
  709,458 uncached tokens，round elapsed 4,005.159505 秒；13/13 telemetry 完整，0 次 host validation retry，唯一 generation limit 仍为每个
  logical turn 5,400 秒。
- 权威终态为 report `status=complete`、workflow `awaiting_review`。数据库 cleanup 为 `ready`，临时数据库与 owner/app/data/control 四角色均无残留。
- 经 host-only awaiting-review capability 审查，候选为 4 files / 90,840 bytes；入口接口和基础身份、正文、媒体、抓取时间设计基本成立，真实 initial
  trial 通过，但业务结论仍为 **REJECT / 可修复**。
- 确定性缺陷集中在通用状态机语义：短尾分页不会终止；失败恢复会丢 checkpoint；部分 retry 状态无可达 selector；listing 或正文变化不会可靠重开
  已完成 detail/media；消失关系与旧媒体不能完整失活。
- 完整性与公平性仍不足：部分作品媒体类型及小说内嵌媒体/关系未覆盖；限流和 phase fallback 可能长期偏向固定 seed；trial 只证明每类至少一个
  artifact，没有证明 expected media 全部闭合。
- 事务与失败语义也阻止接受：deadline/transport 异常可能回滚已完成前缀和公平轮转；全 classified failure 或全部 unresolved 仍可能伪装成功；
  plan 身份绑定与 artifact 关联原子性不充分；主动计划无条件启用且 unchanged probe 也报告 progress。
- 下一轮前仅补充站点无关的 guide/host semantic gates：稳定 page span 判终止、失败原子步骤 checkpoint、retry 可达性、change carrier 触发重验与
  stale closure、公平持久轮转、all-failed 不得成功、deadline 前缀提交及 `complete_count == expected_count`。这些属于流程约束缺口，暂不归因
  Terra/max 上限，r108 继续同档位验证。

## r108 fresh Terra/max: validated candidate rejected by isolated review

- `r108-preflight` 达到 `ready` 且未调用模型；24/24 authoring surface、匿名认证/provider transport、隔离权限、reference v34、approved
  knowledge、数据库/四角色 cleanup 均闭合，模型只见 `direct`、`pool:auto` 或 opaque route；`pool:auto` 对真实入口一次 HTTP 200。
- r108 使用真实 `gpt-5.6-terra/max`，2 个 logical turns / generation invocations 共 76 tools、47 exec、4,080,587 total tokens、
  246,731 uncached tokens、1,621.244056 秒 model elapsed；round wall 1,657.738856 秒。telemetry 完整，0 次 host validation retry，唯一
  generation limit 是每个 logical turn 5,400 秒 deadline。
- 权威终态为 report `status=complete`、workflow `awaiting_review`。候选为 6 files / 116,732 bytes；visibility/digest/cleanup admission 通过后，
  仅用 report-bound `list/read` capability 分块审查，未直接读取 report、candidate、rollout、session 或 raw model output，也未导入、运行或联网执行候选。
- 业务结论为 **REJECT / 可修复**。多页 completed collection 的 unchanged newest probe 会重入旧 generation，随后旧 page checkpoint 被反复命中却
  计为成功，形成固定页 livelock；跨页 content signature 又混入请求页与分页元数据，不能识别服务端回放同一内容。
- retry/fairness truth 与宿主根事务冲突：全失败先写本地 failure state 后抛错会整体回滚；exhausted/unresolved-only 随后可变成零工作正常返回；deadline
  或 transport 也可能回滚已完成前缀并固定重选同一 lane。请求 `plan_id` 只判正整数，trial 还使用字面量，没有绑定当前 apex+entrypoint 的 active plan。
- 内容更新但媒体 URL/manifest 未变时会保留 artifact 却把 item 重置为 pending，selector 又只选无 artifact 成员，因而永久不可闭合。显式空正文会保留
  旧 current value；old-boundary 不能可靠闭合 stale membership，且多页关系无全局顺序。动画、小说 embedded media/series 与最大可信静态媒体覆盖不足。
- 资源/原子性也不合格：scheduler seconds 未 clamp 到 literal lifecycle wall，HTTP 无 remaining timeout，循环未核算 invocation-wide RPC bytes；
  non-rollback artifact 之后的关联 miss 被当作可恢复单位错误，混合成败轮次可提交未引用 effect；多处 store 在完整验证前写入或不检查 parent rowcount。
- trial 的真实三入口 happy path、初次小说正文、静态 original manifest/cardinality 与 artifact 保存为正向证据，但只选单页静态代表，未验证 declared variants、
  complete→unchanged recurrence、重复 enrich、manifest/media scheduler、失败恢复或 stale closure。主动周期发现本身有价值，当前实现尚不适合生产。
- report-bound candidate knowledge inspection 为 `topics=[]`，没有晋升或向下一轮传入任何站点、主题、selector、时间戳、候选代码或运行日记。数据库与
  owner/app/data/control 四角色 cleanup 均为 `ready`。

## v55/v113/v35 after r108: compact invariants and one conservative semantic gate

- 通用 prompt/guide/reference 升为 `site-ai-agent-fresh-v55` / `site-ai-generation-guide-v113` /
  `webarchiver-site-ai-production-source-snapshot-v35`。Codex/Claude 主 prompt 为 8,522 / 8,542 chars；11 个按需 guide 合计 27,001 / 27,050，
  最大 topic 6,295。固定输入仍不含目标站点、主题、代理坐标、模型档位、历史轮次或候选产物。
- 主 prompt 只提升最关键的不变量：completed unchanged probe 保持 complete 且不算 progress；repeat/ambiguity 不得成功；真实 active plan identity；
  omitted 与 explicit empty/null 的当前值语义；non-rollback persistence 后关联失败为 fatal；runtime wall、remaining timeout 与 invocation-wide RPC accounting。
- recurrence/content/data guide 以替换压缩而非追加日记的方式补齐 content signature 与 checkpoint identity 分离、steady completed trial、最大可信 media/全部
  declared variants、unchanged artifact completion refresh、plan identity、显式 deletion closure 及关联原子性；不包含任何站点算法或 selector。
- 静态门禁新增 `literal_plan_id_in_scheduler_request`，仅拒绝无 unpack/重复键、完整精确 scheduler 字典中的正整数字面量 plan ID，反馈仍只有
  `rule/path/line`。坐标进入 fingerprint 的名称启发式会误伤合法 request/cache/checkpoint identity，故未加入硬门禁，交由通用 guide 与 trial 证明。
- 聚焦 prompt/guide/reference/semantic/validation 回归、Black `--fast --check` 与 `git diff --check` 已通过。Terra/max 在 r108 已读取 7 个 guide topic，
  完整 `tests/unit/test_site_ai_*.py` 跑到 100%、exit 0；Codex 0.147 permission integration canary 实际执行 1 项通过；源码树外
  `compileall` 及 `src/scripts/tests/migrations` 零 pycache/pyc 检查通过。Terra/max 在 r108 已读取 7 个 guide topic，却仍违反其中多条明确规则，
  现有证据足以提升模型而非继续膨胀 prompt；r109 使用 `gpt-5.6-sol/max`，仍只有每 logical turn 5,400 秒 deadline。

## r109 fresh Sol/max: richer coverage, but failure and frontier semantics still reject

- `r109-preflight` 在 7.498047 秒内 `ready` 且未调用模型；reference v35 为 324 files / 4,474,186 bytes，24/24 authoring surface、
  exact-source receipt、匿名权限/provider transport、approved knowledge、数据库/四角色 cleanup 均闭合，`pool:auto` 一次 HTTP 200。
- r109 使用真实 `gpt-5.6-sol/max`，1 个 logical turn / invocation 共 85 tools、54 exec、3,107,022 total tokens、209,614 uncached tokens，
  model elapsed 1,406.481116 秒、round wall 1,446.733797 秒。telemetry 完整、0 host validation retry，唯一 generation limit 仍为 5,400 秒；
  权威终态 `status=complete`、workflow `awaiting_review`，不是超时、provider 或预算失败。
- 候选为 6 files / 117,757 bytes。五路独立审查只用 report-bound immutable 20KB `list/read` capability；未直接打开 report/candidate、未执行/import、
  未联网/DB、未读 rollout/session/raw model output。candidate knowledge inspection 再次 `topics=[]`，无自动晋升或后续输入污染。
- 业务结论仍为 **REJECT / 可修复**。`run` catch 每个非-budget site error 后都把该单位计为 unchanged，末尾 all-failed raise 又要求
  `unchanged==0`，因此该失败条件逻辑上不可达；任意连续/全部失败均可正常返回 `status=ok` 并让宿主视为健康计划。
- retry 计数错误地共享整个 seed，跨 item/detail/manifest/media 的不连续错误也可累积 exhaustion；exhausted 后只 probe page 1，首屏签名未变即永远
  不再回到原失败 work。blocked page 的既有 error_count/status 无替换或 resolve 路径；合法 `total==0` 空终页又被无条件 nonempty row 要求拒绝。
- completed frontier 只比较 page-1 有效实体序列，不包含 total/lastPage/raw/error shape；首屏不变而深页增删、terminal metadata 或 malformed row 改变时
  不重扫。listing carrier 改变但 source_updated_at 未变也会走 compatible fast-path，detail/media 不重开。seed 内 item/media owner 仍可能被大 unit 独占。
- stale closure 在计算 `global_complete` 前就关闭全部旧 membership；即使 current count 不等于 source total 且明确 `global_complete=false`，也会产生伪删除。
  schema 无核心 FK、物理兼容只验 schema_version；prepare 重入会把 paused/degraded plan 强制 active 并清 failure/backoff。
- trial 正向完成三 exact seed 首项的真实 detail/media artifact，active plan identity、listing stage→verify→finalize 与 steady non-progress；但 direct archive
  已留下 compatible complete items，后续 scheduler 走 fast-path，未证明生产 detail→manifest→media checkpoint。只严格 steady 第一个 seed，也未必覆盖 static+
  Ugoira、多页 manga、novel embedded、受控失败恢复或所有声明 variant。安全投影的 13 次 `target_blocked` 不能替代这些分支证据。
- 正向质量相比 r108 明显提升：plan_id 严格绑定 apex+entrypoint+active row；stable page span/lastPage、page/item/media checkpoint、seed rotation、wall clamp/
  remaining timeout、HTTP/store RPC 估算、artifact 前 `FOR UPDATE` 与 fatal post-store association 均存在；小说正文/cover/embedded original、静态每页 original、
  Ugoira ZIP+frame delay 和 version-scoped media 均有实现。缺陷仍属通用状态机语义，不是站点特例。
- r110 前只压缩补充 frontier identity 与 repeat content identity 分离、per-work retry scope、failure 不计 unchanged、空 terminal、blocked-page recovery、clean-scope
  production scheduler trial。Sol/max 已在一个 turn 内高质量覆盖多数复杂分支但仍漏核心逻辑，下一轮升为 `gpt-5.6-sol/ultra`，保持唯一 5,400 秒 deadline。

## v56/v114/v36 before r110: closed failure semantics and hard time-only execution

- 通用输入冻结为 `site-ai-agent-fresh-v56` / `site-ai-generation-guide-v114` /
  `webarchiver-site-ai-production-source-snapshot-v36`。Codex/Claude 主 prompt 为 8,579 / 8,599 chars；11 个按需 guide 合计
  27,049 / 27,050，最大 topic 6,295。固定 prompt、guide、reference 与 tool schema 对目标站点、主题、真实代理坐标、历史轮次和候选产物扫描零泄露；
  目标入口与主题仍只由代码拥有的 allowlist context 拼接。
- r109 暴露的通用状态机缺口只做最小规则化：steady frontier identity 同时覆盖实体 carrier、terminal metadata 与 row/error shape；跨页
  repeat identity 与 frontier identity 分离；retry 按 exact work/version 隔离；failure 不计 unchanged；合法 empty terminal 可完成；blocked page
  reobserve 替换 snapshot 并 resolve 消失错误。clean trial 必须从无 compatible-complete shortcut 的 scheduler 路径证明每个 seed 的
  listing/membership/steady recurrence；仅真实声明的 detail/manifest/media shape 需要该路径，只有安全、真实、可复现的失败才声称动态 recovery。
- 新保守静态规则 `unreachable_all_failed_guard` 只识别紧邻 loop 的封闭纯布尔 guard：failure accumulator、counter、handler false transition、
  positive increment 与受限 raise read 必须精确闭合；任何副作用、隐式绑定、反射/动态作用域、额外 handler/transfer 或 loop 与 guard 间语句均放行。
  函数 facts 与 transition map 单次构建，700 条无关 AST 噪音回归通过；反馈仍只有 `rule/path/line`。独立对抗审查最终为 **GO**。
- 5,400 秒从 CLI 默认升级为每 logical Codex turn 的硬上限：parser、内部 limits、preflight receipt 与 `run_round` 均在资源分配前拒绝更大值。
  real-generation 的 `_requested_limits`、environment 与 `run_round` 签名已删除 tool/token budget 参数，receipt 只接受精确
  `{"timeout_seconds": ...}` 与显式 `time_only` profile；环境清除 tool/exec/token/progress/idle/resume 限制，正式路径只构造
  `_TimeOnlyGenerator`，validation revision 获得新的 logical-turn deadline。两路独立审查均为 **GO**。
- 冻结前聚焦组合 460 项通过；完整 `tests/unit/test_site_ai_*.py` 运行至 100%、exit 0；Codex permission integration canary 实际执行
  1 项通过且未 skip。相关文件 Black `--fast --check`、全工作树 `git diff --check`、源码树外 compileall 均通过；清理后
  `src/scripts/tests/migrations` 中 `__pycache__`、pyc、pyo 均为 0。下一步只创建 fresh `r110-preflight`，精确绑定
  `gpt-5.6-sol/ultra` 与唯一 5,400 秒限制；ready 后冻结源码再运行真实 r110。

## r110 fresh Sol/ultra: finalized candidate rejected by isolated review

- r110 使用真实 `gpt-5.6-sol/ultra`，4 个 logical turns / generation invocations 共 244 tools、91 exec、7,351,818 total tokens、
  287,754 uncached tokens、2,299.323132 秒 model elapsed，round wall 2,351.61605 秒。telemetry 完整，0 次 host validation retry；唯一
  generation limit 是每个 logical turn 5,400 秒 deadline，没有 tool、exec、token、revision 或 idle/progress 停止预算。
- 运行正常 finalized，权威终态为 report `status=complete`、workflow 与 candidate outcome 均为 `awaiting_review`。数据库 cleanup ready，临时数据库
  及 owner/app/data/control 四角色残留均为 0；候选为 3 files / 48,329 bytes。
- 四路独立审查仅使用 host-only、安全且有界的 report-bound CLI `list/read` 能力；未直接读取 report/candidate、rollout、session 或 raw model
  output，未导入、执行或联网运行候选。candidate knowledge inspection 为 `topics=[]`，没有自动晋升或向后续生成输入传递本轮内容。
- 业务结论为 **REJECT / 可修复**，且不是 model 能力或 5,400 秒时间不足：候选已经在充足时间内完成并通过宿主验证，阻止接纳的是动态证明与通用状态机/
  原子性语义缺陷。
- trial 绕过 production scheduler 并使用伪造的 capture/artifact 标识，因而没有证明真实调度、持久化和媒体闭环；调度预算对实际 detail、manifest 与多次
  media fetch 少计，可能突破 `max_fetches`。单个 poison work 又缺少可提交的 per-work failure/retry 状态，会回滚整轮并持续饿死其他工作。
- source 内容更新不能可靠重开已完成的 detail/media；manifest 缩减不能完整关闭旧成员；completed frontier 的 page-1 与 terminal signature 口径不一致，
  会造成无效重扫或漏扫。`prepare` 重入还会重置 paused/degraded 状态、失败计数与 backoff。
- non-rollback capture/artifact 写入后的关联失败没有被作为致命原子性错误处理，可能留下未关联 effect。下一轮优先把 production scheduler trial、真实
  capture association、精确 fetch accounting、failure isolation、更新/缩减闭环与 frontier/prepare 不变量变成 host semantic gates；prompt/guide 只做
  站点无关的压缩澄清，不继续堆叠已明确规则。在首个业务合格候选前不启动 Luna/Terra/Sol × effort 矩阵。

## v57/v115/v37 before r111: production-path probes and literal archive-identity gate

- 通用输入冻结为 `site-ai-agent-fresh-v57` / `site-ai-generation-guide-v115` /
  `webarchiver-site-ai-production-source-snapshot-v37`。Codex/Claude 主 prompt 为 8,562 / 8,582 chars；guide 在补齐状态机不变量后反而净缩短
  468 chars。固定 prompt、guide 与 approved knowledge 对目标站点、主题、真实代理坐标、历史轮次、report/artifact/session 标识扫描零泄露；目标入口和
  主题仍只由 benchmark 代码的 allowlist context 注入。
- prompt 只新增站点无关的关键约束：prepare 只补缺失 seed/plan 并保留 plan identity、暂停/降级、失败、due/backoff；所有候选发起的
  network/archive attempt 均预扣同一 `max_fetches`；poison unit 可寻址隔离且不能饿死 sibling；trial 必须在宿主 initial production probe 已推进状态后，
  使用真实 helper IDs 验证 durable association。source-version reopen、manifest shrink closure、per-work retry ceiling 等细节留在按需 guide，未继续膨胀
  主 prompt。
- frozen validation 现在在同一 rollback transaction 内执行 `prepare → initial production-router probe → trial → recurrence probe`。只选择 active 且
  `interval_seconds IS NOT NULL` 的计划，两次 probe 精确绑定同一非空 `(plan_id, entrypoint, interval)` 集合；每计划、每阶段以
  `max_fetches=1` 调用真实 router，并由 host-only phase counter 要求恰好一次 network/archive attempt 且恰好一次 URL + HTTP 2xx success。计数不依赖
  64 行 trace，因此空跑、多抓、失败抓取、删除或替换计划均 fail closed；轻量测试 fake 仍调用 router，只显式跳过生产 evidence 强制。
- 新静态规则 `trial_literal_archive_identity` 只沿 `lifecycle.trial` 的闭合候选相对调用图，拒绝 SQL `VALUES`、静态 list/tuple/dict 参数以及同模块、
  跨模块和多跳 helper 传播中的正整数字面量 `capture_id` / `artifact_id` / request/response artifact ID；真实
  `ctx.archive_capture()` 动态返回值正常放行。动态 SQL、alias、nested/lambda 与复合表达式保守 fail-open，由 production probes、frozen runtime 和隔离业务
  审查兜底；函数 AST facts 已缓存，large-AST 有界工作回归保持通过。
- 冻结后完整 `tests/unit/test_site_ai_*.py` 跑至 100%、exit 0；CLI/Codex/preflight/benchmark/model-visibility/proxy/knowledge 聚焦组合、semantic/validation/
  prompt/reference 聚焦组合均通过；Codex permission integration 实际执行 1 项通过。13 个相关文件 Black check、全工作树 `git diff --check` 通过。
  Approved knowledge 仍只有通用 `index.md`（1 file / 467 bytes），candidate knowledge 无跨轮输入或自动晋升。
- 隔离审计为 **GO**：每次生成使用随机匿名 workspace 与 `CODEX_HOME`，只复制本机认证、选中 provider transport、service tier 和安全 transport 设置；
  model/effort 通过专用参数唯一覆盖，额外 config override 一律拒绝。同一 logical turn 内的 retry/resume 共用一个 5,400 秒绝对 deadline，且没有 tool、exec、
  token、idle/progress 或 resume 限额。真实代理坐标只进入宿主 pool，模型只见 `direct`、`pool:auto` 或 opaque route。r111 保持
  `gpt-5.6-sol/ultra` 以隔离新增 host gates 的变量；首个业务 ACCEPT 前仍不运行模型矩阵。

## r111 fresh Sol/ultra: refused after terminal authoring-stage violation

- `r111-preflight` 在 7.353287 秒内达到 `ready`。r111 使用真实 `gpt-5.6-sol/ultra`，1 个 logical turn 共 145 tools、91 exec、
  9,005,842 total tokens、392,210 uncached tokens；model elapsed 2,961.799789 秒，round wall 2,974.70612 秒，telemetry 完整。
- 权威终态为 report `status=complete`、workflow `refused`、candidate outcome `refused_no_candidate`。最后安全序列是 seq 144
  validation 成功，随后 seq 145 patch 被宿主以 `authoring_stage_terminal_required` 拒绝。
- 本轮没有可审查候选，不得检视、恢复或事后补造候选。数据库 cleanup 为 `ready`，owner/app/data/control 四角色清理均为
  `ready`。在出现首个业务合格候选前，仍不启动模型/effort 矩阵。

## v58/v115/v38 before r112: sealed-terminal settlement and monotonic proof binding

- 通用输入冻结为 `site-ai-agent-fresh-v58` / `site-ai-generation-guide-v115` /
  `webarchiver-site-ai-production-source-snapshot-v38`。successful static validation 后的 terminal rejection 现在返回状态特异反馈：已封存的同一树未被
  rejected call 改变，应停止调用工具并 `finish`，不得仅因该 rejection 转为 refusal；其他 terminal 原因不会被误报为已验证。主 prompt 以压缩替换结尾
  的方式同步要求 validation `ok` 后不再调用工具，未加入站点特异提示或历史输出。
- 模型若仍明确 refusal，宿主不把它改写为 `finish`、`READY` 或 awaiting review。只有 broker 已 sealed、成功 validation digest 与当前重捕获树一致，且同一
  invocation 的 visibility audit/attestation 精确绑定 digest、file count 和 bytes，才保留 `refused_with_audited_draft`；workflow 仍为 `STOP/refused`，不会进入
  动态 validation、发布或激活。对应 host-only review capability 每次重新验证 report/tree binding，仅提供 `list/read` 和默认最多 20,000 bytes 的有界读取，
  无 write、execute、import、network 或 DB 能力；invocation ordinal 必须精确绑定当前 refusal。
- audited proof 改为由 adapter 以单调 host proof generation 最后原子提交 tree/digest/visibility。外层 wrapper 只有在 generation 恰好增加 1 且 proof
  identity 同步更新时，才把当前 invocation ordinal 绑定到新证明；旧证明保持旧 ordinal。私换 proof 字段、伪增、跳代或以既有 proof 初始化均 fail closed，
  消除了 stale proof 被错误归属到后续 invocation 的路径。
- 最终 fresh Codex/Claude prompt 为 8,576 / 8,596 chars，revision prompt 为 3,437 / 3,416 chars；guide 为 11 topics、合计
  26,581 chars、最大 topic 6,295。reference 为 324 files（323 content files）、4,525,147 bytes，snapshot SHA-256
  `5fff3234be4adf25d341b3d340366657c9a923040d6dc60f2d258c4114de829d`，manifest SHA-256
  `fedfa3392cc7b412e554b228207c17cf2f88d0f9963695b290d5e73639816739`。Approved knowledge 仍只有通用 `index.md`（1 file / 467 bytes）。
- 冻结前完整 `tests/unit/test_site_ai_*.py` 跑到 100%、exit 0；Codex permission integration 实际执行 1 项通过。相关文件 Black check、全工作树
  `git diff --check` 及 model-visible 输入的目标、主题、真实代理坐标、历史轮次和运行产物泄漏扫描均通过。r112 继续使用
  `gpt-5.6-sol/ultra` 作为对照，唯一 generation 限制仍为每 logical Codex turn 5,400 秒；首个业务 ACCEPT 前继续禁止模型/effort 矩阵。

## r112 fresh Sol/ultra: sole deadline exhausted before auditable candidate closure

- r112 使用真实 `gpt-5.6-sol/ultra`，唯一 logical turn 精确运行 5,399.754829 秒后自然以 CLI exit 2 结束；共 176 次 tool call、
  110 次 exec attempt、12,761,088 total tokens 与 612,608 uncached tokens。唯一限制仍是该 logical turn 的 5,400 秒总运行时限。
- 权威安全投影为 report/workflow `failed`、`candidate_outcome=failed_no_candidate`。前 68 次工具调用主要用于探索，第 69 次才首次建立草稿，
  且从未调用 `validate_candidate`；closure 保持 open，因此没有可审计、可恢复或可事后补签的候选，后续轮次不得读取或复用任何 r112 草稿内容。
- 运行中有 27 个失败工具事件，主要可归为通用 CAS/参数使用摩擦；没有证据表明目标响应、候选正文、代理坐标、认证、宿主秘密或历史轮次产物进入后续
  model-visible 输入。report-bound knowledge inspection 为 `topics=[]`，没有晋升内容。数据库与 owner/app/data/control 四角色 cleanup 均为 `ready`。

## v59/v116/v39 before r113: early convergence, progressive disclosure and actionable tool recovery

- 通用输入升为 `site-ai-agent-fresh-v59` / `site-ai-generation-guide-v116` /
  `webarchiver-site-ai-production-source-snapshot-v39`。Codex/Claude fresh prompt 为 8,568 / 8,588 chars；guide 仍为 11 个按需 topic，
  合计 26,718 chars、最大 topic 6,295。默认不读 guide/reference：先命名一个阻塞缺口并读匹配 topic；仅在仍有明确 production-interface 问题时，
  才搜索一个 exact symbol/literal 并读取其顶层定义，足够写作或验证后立即停止。
- time-only broker 在约 60% 与 80% wall time 只返回两次单调、非终止 advisory，提醒先完成最小可验证树并尽早验证；全部工具始终可用到唯一 deadline，
  advisory 不增加 gate、配额或停止条件。草稿 patch 的 `old == new` 在 executor 前返回有索引但不含源码值的 `invalid_tool_arguments`；schema 同步要求
  从当前 read 原样复制唯一 old、带足上下文并删除 no-op replacement，保持 exact CAS。
- live fetch 对 unavailable/unknown route 只返回当前安全 catalog 中不同的 `direct`、`pool:auto` 或 opaque retry route，不自动发第二次网络请求；unknown/
  expired handle 明示只保留最近 8 个 textual handles，禁止猜测或重试旧 handle，确有必要时才从原 URL 最多重取一次。互斥参数反馈直接指出冲突字段，
  HTTP non-2xx 仍作为应用证据；所有反馈都不暴露宿主代理坐标、凭据或未知 handle。
- 冻结前完整 `tests/unit/test_site_ai_*.py` 跑到 100%、exit 0；Codex permission integration canary 实际执行 1 项通过；13 个本轮相关文件 Black check 与
  全工作树 `git diff --check` 通过。固定 model-visible 输入仍不含目标站点、主题、真实代理坐标、历史 round/session/rollout、候选产物或认证信息。
  r113 继续使用 `gpt-5.6-sol/ultra` 隔离流程变量，唯一 generation 限制为每 logical Codex turn 的 5,400 秒总运行时限；首个业务 ACCEPT 前仍不运行矩阵。

## r113 fresh Sol/ultra: earlier draft, but the sole deadline still expired before validation

- `r113-preflight` 在 7.373849 秒内达到 `ready` 且未调用模型；24/24 authoring surface、匿名权限/provider transport、reference v39、approved
  knowledge、数据库与四角色 cleanup 均闭合，`pool:auto` 对真实入口一次 HTTP 200。正式 r113 使用真实 `gpt-5.6-sol/ultra`，唯一限制仍为
  每 logical Codex turn 5,400 秒。
- 唯一 turn 在 5,399.747483 秒 model elapsed 后自然 exit 2；共 59 tools、45 exec、2,731,302 total tokens 与 239,398 uncached tokens。
  权威安全投影为 report/workflow `failed`、`candidate_outcome=failed_no_candidate`，closure 始终 open，0 host validation retry。
- r113 到 sequence 49 才首次写 draft，但比 r112 的 sequence 69 有所提前；随后完成多次 write/patch，并能从 invalid arguments 与一次
  replacement-cardinality conflict 继续恢复。然而总计前 48 次调用仍以 live evidence、guide/reference exploration 为主，最终从未调用
  `validate_candidate`。调用 sequence 不能换算 wall percentage，只能证明两轮均长期先探索且未闭环。
- stderr 只出现一次通用 `DraftFileConflictError` 宿主调用栈，无候选正文、目标响应、主题、代理坐标、认证、session 或 rollout 内容。不得读取、恢复或
  补签 r113 草稿。report-bound knowledge inspection 为 `topics=[]`，没有任何下一轮输入；数据库与 owner/app/data/control 四角色 cleanup ready。

## v60/v117/v40 before r114: representative evidence, early tree and staged time advisories

- 通用输入升为 `site-ai-agent-fresh-v60` / `site-ai-generation-guide-v117` /
  `webarchiver-site-ai-production-source-snapshot-v40`。Codex/Claude fresh prompt 为 8,581 / 8,585 chars；fresh tool hint 从 1,565 压到 1,387 chars。
  默认顺序变为：对每个 distinct entry shape 批量取得代表性当前证据；一旦足以确定端到端设计便写最小完整树，不等待 broad mapping；随后逐个关闭当前树
  无法证明的 named required gap；只有业务缺口均关闭后才调用会封存候选的 `validate_candidate`。代表性证据只指导设计，绝不证明完整性。
- time-only advisory 从 60%/80% 改为 30%/50%/70%：30% 仅在当前真实树缺少 router.py/lifecycle.py skeleton 时提示建树；50% 提示收敛为最小完整有用候选；
  70% 提示停止可选扩展并立即验证。提醒只附在成功的非 validation 响应，跨档只发最高档，skeleton 状态在每次调用后从真实树重算。所有工具始终准入到
  唯一 deadline，提醒不增加 tool/exec/token/阶段/skeleton gate 或自动停止。
- r114 单一选择 `gpt-5.6-sol/max`：r109 的 Sol/max 曾以 1,406 秒/85 tools 达到 awaiting review，语义覆盖优于 Luna/Terra；而 r112/r113 的 Sol/ultra
  在流程改动前后都精确耗尽 5,400 秒且晚写稿，证明 Ultra 的收敛行为不适合本流程，不是 Sol 能力不足。该单配置假设验证不是模型矩阵；不自动 fallback，
  唯一 generation 限制仍为每 logical Codex turn 5,400 秒。首个业务 ACCEPT 前继续禁止矩阵。

## r114 fresh Sol/max: audited refusal after repeated validation repair

- r114 使用真实 `gpt-5.6-sol/max`，13 个 logical turns / generation invocations 共 86 tools、83 exec、7,968,829 total tokens、
  479,293 uncached tokens；model elapsed 4,785.025137 秒，round wall 5,091.031712 秒。13/13 telemetry、tool delivery 与 closure 记录完整，
  唯一 generation 限制仍为每个 logical turn 5,400 秒。
- 权威安全投影为 report `status=complete`、workflow `refused`、`candidate_outcome=refused_with_audited_draft`；数据库与 owner/app/data/control
  四角色 cleanup 均 `ready`。草稿为 4 files / 63,906 bytes，digest
  `8d02a48b5d67c5b0764d853768554efa1317d919e4d84787cad2882e354ff647`；report-bound candidate knowledge 为 `topics=[]`，没有晋升或跨轮输入。
- 13 次调用中前 12 次均完成静态 validation，最终 refusal 绑定上一份 immutable audited draft；未把 refusal 改写为 READY 或进入发布。首轮先取得代表性
  证据并建立树，后续修复调用保持小而集中，但动态 rollback validation 仍未闭合为可进入人工审阅的候选。
- 三路独立业务审查一致 **REJECT / 可修复**：trial 没有真正闭合 detail/media；媒体验证不足；响应时间 fallback 错误；内容变化后的 reopen 与 stale
  closure 不可靠；公平队列可能长期饿死；all-failed、事务边界与 deadline accounting 仍不充分。该结论只通过 report-bound refused-draft
  `list/read` 能力取得；未直接访问、导入、执行或联网运行候选，也未把候选正文或模型输出带入后续提示。

## v63/v118/v41 before r115: canonical value-free validation feedback

- 通用输入冻结为 `site-ai-agent-fresh-v63` / `site-ai-generation-guide-v118` /
  `webarchiver-site-ai-production-source-snapshot-v41`。固定 prompt/guide/reference 继续站点无关；目标入口与主题只由代码拥有的 TARGET CONTEXT 注入，真实代理
  坐标仍只存在宿主池，模型只见 `direct`、`pool:auto` 或 opaque route。r115 将回到用户指定的起始档 `gpt-5.6-luna/max`，唯一限制为每 logical
  Codex turn 5,400 秒；继承本机认证、provider transport、service tier 与 compression，匿名隔离 `CODEX_HOME`，不复用 r114 会话或产物。
- validation feedback 现在由 producer/consumer 共享 strict codec：拒绝 duplicate key、NaN/Infinity、unknown/null 条件字段、非法递归、嵌套 NoOp 与超过
  4,000 UTF-8 bytes 的输入；adapter 在 broker/model 启动前重建 canonical JSON。Invocation failure 是异常链叶节点，模型只见固定
  `InvocationFailed / candidate execution failed` 与私有 supervisor seal 证明的宿主 `prepare|trial|run` stage；候选 exception type/message、traceback
  frame/path/function、DB code/reason/context/position、URL/ID/正文及 cause/context 全部不跨 prompt。宿主仍可在内部异常审计保留 frame/DB 信息。
- 独立对抗审计实际复现候选可借 `ctx.db._raise_error(...)` 伪造 allowlisted DB provenance，也可用 dynamic code object 伪造 traceback filename/function；
  删除这些模型可见字段后审计结论为 **GO**。Lifecycle contract issue 改用私有 sealed typed projection：只有宿主确认函数确实 absent 时才产生固定
  `missing_prepare` / `missing_trial`，其余为 `invalid_contract`；不再按异常正文子串猜分类。Fingerprint 只接纳同一 canonical schema，不再对任意动态 JSON
  建内部 fallback。
- 冻结前 validation/prompt/adapter/supervisor/runner 定向组合全部通过；完整 Site-AI 门槛首次运行仅暴露 3 个 benchmark opaque fixture 与 1 个旧 prompt
  断言仍使用 pre-codec schema，更新为 canonical fixture/新 policy 后 4 项定向通过。最终完整门槛、权限 canary、Black、`git diff --check` 与污染扫描须在
  创建 r115 preflight 前再次全部通过；首个业务 ACCEPT 前继续禁止模型/effort 矩阵。

## r115 fresh Luna/max: static seal reached, but terminal settlement failed

- `r115-preflight` 约 8.26 秒内达到 `ready` 且未调用模型；24/24 authoring tools、匿名权限/provider transport、reference v41（325 files / 4,542,444
  bytes）、approved knowledge（1 file / 467 bytes）、数据库与 owner/app/data/control 四角色 cleanup 均闭合，`pool:auto` 对真实入口一次 HTTP 200。
- 正式 r115 使用用户指定的起始档 `gpt-5.6-luna/max`。唯一 logical turn 运行 1,721.447264 秒后 exit 2，明显早于唯一的 5,400 秒总运行时限；权威
  安全投影为 report/workflow `failed`、`candidate_outcome=failed_no_candidate`。
- 本轮 1 次 generation invocation 共 41 次 authoring tool call；第 35、39 次 `validate_candidate` 失败，第 41 次成功并把 closure 封存为
  `terminal_only`。但 invocation disposition 仍为 `error`，usage delta 缺失且 telemetry incomplete：静态候选验证成功只证明 broker callback 与封存事件，
  不证明 CLI 最终 control envelope、rollout/session 审计、adapter candidate publication 或 runner 的 frozen rollback validation 已完成。
- report-bound knowledge inspection 为 `topics=[]`，数据库及四角色 cleanup 全部 `ready`。由于没有宿主发布并绑定的 audited candidate，本轮不得读取、恢复、
  复用或评价失败草稿；当前只可归为生成后的基础设施/终态结算失败，不能归因于 Luna/max 的输出质量，也不应提升模型或 effort。下一轮先补齐固定、无内容泄漏的
  terminal failure 与 incomplete-usage 分类，再以全新隔离状态重跑 Luna/max；首个业务 ACCEPT 前继续禁止模型矩阵。

## v63/v118/v42 after r115: fixed terminal-failure observability

- r115 已证明 Luna/max 能在 5,400 秒时限内收敛到静态验证成功，因此本轮不改通用主 prompt 或渐进 guide：继续保持
  `site-ai-agent-fresh-v63` / `site-ai-generation-guide-v118`，避免把宿主终态故障误当成模型提示缺口。生产源码变化使 clean-room reference 升为
  `webarchiver-site-ai-production-source-snapshot-v42`；下一轮必须重新 preflight 并精确绑定该新快照。
- time-only invocation 对缺失 usage delta 新增固定、无动态值的原因码，只区分 elapsed、turn count、stream presence/profile、usage accounting 与 observed
  counter 形状；完整 usage 不携带原因。generation failure 由宿主私有 seal 产生固定 phase/action，穿过 generation/adapter 后仅投影闭集枚举，绝不解析或复制
  exception、stderr、session、rollout、URL、路径、候选内容或 provider 文本。finalized report capability 同步只输出固定 failure classification，未知旧报告统一
  `unknown/unclassified_failure`。
- 该改动只增强宿主可观测性，不把 successful `validate_candidate` 自动改写为 finish，不恢复未发布草稿，也不伪造缺失 token。冻结验证通过后创建全新的
  r116 preflight/run，仍使用 `gpt-5.6-luna/max` 与每 logical turn 唯一 5,400 秒上限。

## r116 fresh Luna/max: fast sealed revisions, but runtime-contract mismatch

- `r116-preflight` 在 7.753055 秒内达到 `ready` 且未调用模型；24/24 authoring tools、匿名权限/provider transport、reference v42
  （325 files / 4,554,445 bytes）、approved knowledge（1 file / 467 bytes）、数据库与 owner/app/data/control 四角色 cleanup 均闭合，
  `pool:auto` 对真实入口一次 HTTP 200。固定 model-visible 输入的目标、主题、真实代理坐标、r115 和历史候选扫描均为零命中。
- 正式 r116 使用真实 `gpt-5.6-luna/max`，2 个独立 validation turns 共运行 720.036886 秒；25 tools、25 exec、686,832 total tokens、
  80,112 uncached tokens，telemetry、delivery 与 closure 完整。两轮均静态 validation 成功并封存候选，但权威安全投影为 report/workflow
  `failed`、`candidate_outcome=failed_with_audited_draft`、`host_validation_retries=0`；现有 workflow failure 投影仍只能给出
  `unknown/unclassified_failure`。report-bound knowledge inspection 为 `topics=[]`，数据库及四角色 cleanup 均 `ready`。
- 仅通过 report-bound failed-draft `list/read` 能力做了两路独立只读审查；未直接访问 report、session、rollout 或临时运行目录，也未执行、导入或联网运行候选。
  两路一致 **REJECT**：候选使用了不存在的 `ctx.db.cursor()` 和错误的 HTTP response 字段，DDL 与实际写表不闭合，硬编码 apex ID，媒体未形成持久内容，
  三入口公平性、增量游标、真实调度注册、deadline、重试/backoff 与抓取时间语义均不成立。它在真实 runtime 的首次数据库调用前即会失败，不能评价为业务可用。
- r116 证明 Luna/max 已能快速探索、建树、静态修复和 finish；主要瓶颈是通用 runtime API 披露与高置信静态门禁没有阻止确定性接口误用，而不是 model/effort
  不足。下一轮先以站点无关方式精确化 API/调度契约、增加 value-free AST guard，并补齐可信 workflow failure 分类；不得把 r116 候选正文、站点解析配方或
  历史输出注入 prompt/guide/approved knowledge。首个业务 ACCEPT 前继续禁止模型矩阵。

## v66/v122/v44 before r117: frozen production contract and isolated fresh-run boundary

- 通用生成输入冻结为 `site-ai-agent-fresh-v66` / `site-ai-generation-guide-v122` /
  `webarchiver-site-ai-production-source-snapshot-v44`。Prompt 已精确公开 `ctx.db.execute/scalar/scalars` 的 SQL 与返回合同、helper response 字段及
  `ctx.ensure_crawl_plan(entrypoint, interval_seconds)`；用于宿主控制和安全封存的 runtime 源文件仍存在物理 reference 树中以绑定完整性，但对模型的
  list/search/read 全部隐藏。Codex/Claude fresh prompt 分别为 8,587 / 8,596 chars；11 个 guide topic 合计 27,097 chars、最大 topic 6,164 chars。
- 候选包在无公网和无宿主网络的 netns 中运行，出站、归档与持久化只能经由宿主 helper；runtime helper 不接收 route，authoring 阶段只能从
  `direct` / `pool:auto` / opaque route 中选择。主动周期计划通过 `ensure_crawl_plan` 以宿主绑定、事务内、create-only 语义注册。
- 生产 plan 执行的 `max_fetches/max_seconds` 改为宿主原子预扣和终态 latch，预算耗尽使用独立 continuation CAS，不可由候选吞掉或伪造。平台结算通道已修正为
  真实 `control_execute` / `PlatformResult` 合同，不再依赖不存在的 cursor-like 返回值。
- Codex subprocess 环境由空 allowlist 构造：固定匿名 `HOME/CODEX_HOME`，只保留基础 locale/PATH、明确 proxy/TLS transport 与选中 provider 引用的凭据环境名；
  provider 环境引用与 shell、MCP、transport、CA 或隔离路径的 reserved name 发生大小写无关冲突时 fail closed。Preflight 与正式运行复用同一环境构造器。
- 整个 preflight/run 轮次由 repository-directory fd 上的排他锁串行化。Fresh reset 只用 no-follow、directory-fd anchored delete 清除未批准 candidate knowledge，保留
  approved global knowledge，并在继续前证明 candidate 不存在；数据库和四角色仍按整轮初始状态重建。
- 固定输入审计确认：通用 prompt/guide/reference/approved knowledge 不含目标站点、主题、真实代理坐标或历史轮次产物；站点和主题只由 benchmark 代码的
  TARGET CONTEXT 显式注入，真实代理只进入宿主池，模型仅见安全 route 名。r117 仍固定为 `gpt-5.6-luna/max`，每个 logical turn 的 retry/resume 共用唯一
  5,400 秒绝对 deadline，除此不设 tool、exec、token、idle/progress 或 resume 上限；首个业务 ACCEPT 前不运行模型矩阵。截至本记录，r117 preflight 和正式运行均尚未启动，
  因而没有 r117 候选或评估结果。

## r117/r117b preflight: startup canary now binds only to a real apex

- `r117-preflight` 在 6.216447 秒后失败，`uses_real_llm=false`。根因是 startup package-0 canary 没有绑定真实 apex，而出站 helper 正确要求
  正整数 apex ID；这是宿主 preflight fixture 不一致，不是模型或候选问题。
- preflight gate 现在选择真实、未删除的 apex：存在时运行完整 lifecycle；fresh 空数据库只运行 transaction/package-0 canary。修复不伪造 apex ID，
  也不放宽 helper 的正 ID 合同；相关 33 项定向测试及 218 项组合测试通过。
- fresh `r117b-preflight` 在 7.073926 秒内达到 `ready`，`uses_real_llm=false`；配置为 `gpt-5.6-luna/max`、每 logical turn
  5,400 秒，绑定 v66/v122/v44、reference SHA-256 `2756…` 与 467 bytes approved knowledge。`pool:auto` 探针返回 HTTP 200，
  24 项工具通过，candidate absent，数据库 cleanup ready。截至本记录，正式 r117b 尚未启动。

## r117b Luna/max: failed mutation audit fixed before r118

- 正式 `r117b` 使用真实 `gpt-5.6-luna/max`，唯一 logical turn 在 3,136.24258 秒后结束，早于 5,400 秒上限。绑定安全投影为
  report/workflow `failed`、`candidate_outcome=failed_no_candidate`、`provider_turn/model_visible_leakage`；数据库及四角色 cleanup 均 `ready`，
  report-bound knowledge inspection 为 `topics=[]`。本轮没有候选查看能力，未读取、恢复、执行或复用任何草稿。
- 低基数工具审计显示模型完成 60 次调用：第 59 次 `validate_candidate` 成功封存，随后一个 authoring 终态拒绝被正常记录。根因不在固定终态响应，
  而在更早失败的 write/patch 调用：旧 JSONL/rollout visibility 只在 mutation 成功时把 schema-declared source leaves 识别为模型源码，导致失败调用中的普通
  源码赋值被 strict credential heuristic 误报。现在 host-proven Webarchiver write/patch 无论 `Ok`/`Err` 都仅把 content/old/new 按
  `model_authored_source` 审计；路径、digest、metadata、结果、伪造 server/tool 与未证明调用继续 strict/fail-closed。
- `validate_candidate` 的同一成功响应现在由宿主附 169 chars（约 38 tokens）的固定 terminal next-action；仅在宿主重捕获 digest 一致后出现，失败或 digest
  mismatch 不附加。这样不增加初始 prompt/schema 成本，也无需在 8,587-char 通用 prompt 中重复已有 finish 规则。
- Host broker/tool/MCP guardrail 不再让普通 Python logger 经 `logging.lastResort` 把 traceback、工具名、phase 或内部路径写到 inherited stderr；模型仍得到
  清洗后的恢复信息，绑定 broker ledger 保留固定 reason code。安全 report projector 的 round 合同同步与 benchmark/receipt 一致，支持 `r117b` 而不放宽非法轮次。
- 修复后完整 `tests/unit/test_site_ai_*.py`、重点 reference/preflight/benchmark/visibility/tool/MCP/broker 组合、Black 与 `git diff --check` 均通过。
  生产源码世代升为 `webarchiver-site-ai-production-source-snapshot-v45`；prompt/guide 继续固定 v66/v122，approved knowledge 仍只有人工批准的 467-byte 通用索引。
  下一轮仍使用 fresh `gpt-5.6-luna/max`，必须先创建全新的 exact-source preflight receipt。

## r118-preflight: host resolver blocked the startup probe

- `r118-preflight` 在 6.273288 秒后为 `not_ready`，`uses_real_llm=false`；唯一失败 section 为 `network`。`pool:auto` 探针两次均返回
  `error=network_target_blocked`、`reason=non_public_target`，因此正式 r118 未启动；这是宿主 preflight 网络策略问题，不能归因于模型或候选质量。
- 其余门槛均 `ready`：24/24 MCP tools、v45 reference、approved knowledge、candidate fresh reset（`removed_previous_candidate=true`、
  `candidate_absent=true`）以及数据库和四角色 cleanup。该 preflight artifact 不复用；诊断闭合后使用新 round 重新 preflight，仍固定
  `gpt-5.6-luna/max`。
- 宿主只读诊断确认真实池端点和三个入口均可返回 HTTP 200；失败发生在 pool route 解析之前。本机 resolver 持续为公开域返回公网 IPv4 与非公网
  `2001::/32` 合成 IPv6，原有 all-answers-public SSRF 门因此正确 fail closed。没有忽略 AAAA、接受合成地址或让代理绕过门禁；后续只在隔离宿主解析环境中
  使用可信 DoH，仍要求每个 A/AAAA 都是公网地址，且不改变冻结的生产源码、prompt、guide、reference 或 approved knowledge。

## r118b preflight/run: ready gate followed by an operator abort

- fresh `r118b-preflight` 在 8.801222 秒内达到 `ready`，`uses_real_llm=false`；`pool:auto` 首次探针 HTTP 200，24/24 MCP、v45 reference、approved knowledge、candidate fresh reset、数据库及 owner/app/data/control 四角色 cleanup 均 `ready`。
- 正式 `r118b` 仍配置为 `gpt-5.6-luna/max`，每 logical turn 唯一上限为 5,400 秒。发现 resolver 包装进程会在 argv/environment 中携带真实代理坐标，而模型获准的正常 `exec` 与宿主共享 `/proc` 后，操作者在业务评价前主动中止，进程 exit 130；这是隔离边界缺口，不能归因于模型、候选质量或 deadline。
- safe report CLI 仅返回固定 `safe report projection unavailable`，因此没有可信的 finalized workflow、candidate outcome、usage、工具调用或模型质量结论。未读取 raw report、candidate、session、rollout、reasoning 或草稿正文；任何可能存在的草稿均视为未审计，不得恢复、评价、执行、复用或事后补签。
- cleanup 已独立精确验证为 evaluation database 残留 0、四角色残留合计 0（`0|0`）；candidate knowledge root absent，approved knowledge 未改动，且无残留 Codex、MCP 或 resolver 进程。后续源码变化已使本次 receipt 失效；下一次使用 fresh exact-source `r118c-preflight` / `r118c`，继续固定 Luna/max 与同一 time-only 合同。

## 2026-08-13 r118b 后历史收尾快照：当时 r118c 仍 NO-GO

- 按操作者要求，本轮在工程边界处停止：没有启动 `r118c-preflight`、真实 LLM、网络 smoke、正式 benchmark、候选执行或模型/effort 矩阵；没有读取 r118b raw report、candidate、session、rollout、reasoning 或草稿，也没有删除实验数据。首个业务 ACCEPT 前仍固定 `gpt-5.6-luna/max` 与每 logical turn 5,400 秒 time-only 合同。
- Codex 0.147 的真实权限集成确认：`/proc` profile deny 只是纵深防御，sandbox 实际提供 fresh private PID namespace/procfs。宿主 PID/decoy、cmdline、environ 与 `ps` 均不可见，`/proc/{1,self}/root` 不能逃逸，PID1/self 的固定敏感环境集合及实际 value canary 被 shell exclusion 清除。审计声明统一为 `private_namespace_scrubbed`，不再误报整个 `/proc` 不可读。相关 unit 与真实 integration 均通过。
- 通用 authoring prompt 升为 `site-ai-agent-fresh-v67`，8,577 chars；guide 保持 `site-ai-generation-guide-v122`，27,097 chars。只做两项站点无关收束：fresh/repair 均在 config 与 PreToolUse guard 双层禁用 Codex Web Search，站点探索只能走项目审计过的 `fetch_live_url`/代理池；全局知识提案改为只有确有新的跨站/站点类型经验时最多写一条，否则不写。目标、主题与入口仍只由 code-owned TARGET CONTEXT 注入，prompt/guide 没有加入目标站点配方。
- Production crawl-plan budget latch 已闭合：`max_seconds` 从宿主 plan/router 边界、身份复核之前计时；每次网络/archive helper 在 backend 副作用前原子预扣，失败也计数。N+1 或 elapsed latch 后先同步 seal 候选 DB ingress，再返回固定 budget error，阻止候选捕获异常后继续写入并随 continuation 提交；fence 失败不可作为 clean continuation commit。相关 190 项组合测试通过。
- 新增 host-only resolver boundary 模块：每轮 fresh/no-cache `dnss`、固定 argv、代理坐标只经 root-owned 0600 EnvironmentFile 注入并在 active 后删除、stdout/stderr/monitoring 关闭、loopback-only、私有 mount namespace 覆盖 `resolv.conf`，receipt 明确只覆盖 application first DNS，不声称 connection-level SSRF、代理二次解析或 rebinding 已闭合。模块定向结果为 15 passed / 1 skipped；**尚未接入 benchmark 生命周期和 report/preflight receipt schema，因此不得启动 r118c**。
- 新增 report/digest-bound、rollback-only disposable acceptance 核心与 CLI：严格绑定 finalized awaiting-review report、preflight、round/model/effort/5,400、candidate digest/inventory、当前 harness 与 target spec；一次性 thread-bound opaque capability；固定 6 total / 2 per-slice network attempts 与 120/30/30 秒 wall/slice/cleanup；receipt 只含低基数状态、计数、布尔与 digest，且 `formal_acceptance_performed=false`、`publication_exercised=false`。CLI 不提供 candidate/URL/主题/代理/allow-network/command/SQL/扩预算参数。11 项 unit 通过；**production disposable executor 仍明确 fail closed (`DisposableAcceptanceUnavailable`)**，所以当前 CLI 必然退出 3 且不写 receipt，不能声称已具备真实业务验收能力。
- Clean-room reference 升为 `webarchiver-site-ai-production-source-snapshot-v47`，并明确排除 resolver 与 disposable acceptance 两个 host-only evaluation/control 模块，避免模型看到代理边界或验收实现；prompt/guide/control 源仍按既有 hidden/excluded 规则处理。
- 冻结后的收尾复验：上述 11 个 unit 文件共收集 570 项，执行结果 569 passed / 1 skipped；真实 Codex permission-profile integration 1 passed；相关文件 `py_compile`、全工作树 `git diff --check` 均通过。未运行完整 repository/frontend/audit/schema/route 门槛，因为操作者要求本轮立即收尾。
- 最终结论为 **NO-GO**：下次继续时必须先完成 resolver→benchmark/receipt 接线及 production rollback-only executor，再冻结源码、跑完整门槛与全新 exact-source preflight。`r118c-preflight` / `r118c` 尚未创建或启动，历史 preflight/receipt/候选均不得复用。

## v68 before r119: web search enabled, host-owned fd-clean launch

- 按 owner 明确要求为 fresh authoring 阶段开启 Codex 原生 Web Search：`SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE="live"` 并在 PreToolUse guard 的 fresh profile 放行 `web_search`；bounded-repair（validation）阶段保持 `disabled` 且不放行，维持最小修复面。web_search 走 provider transport 用于理解公开站点与查找参考爬虫，目标抓取/归档仍只经 MCP fetch/ctx helper 与匿名代理池。主 prompt 升 `site-ai-agent-fresh-v68`，WIRE_FORMAT 由"Web Search is disabled"改为"available…design hints only; 抓取仍走 helper"，长度 codex 8,755 / claude 8,798（bound 提到 8,800）。审计上报 `web_search_enabled/mode` 随 capability profile 精确反映。
- 宿主本机 resolver 现返回真实公网 IPv4/IPv6，r118 的合成 IPv6 SSRF 误拦消失，`require_public_http_url` 放行三入口；`resolver_boundary.py`（DoH+私有 PID ns+root-only EnvironmentFile）未接入运行路径，也无需接入，因此不存在 r118b 的 resolver 代理坐标 `/proc` 泄漏进程。
- 运行环境（交互 harness）会把可继承 socket 泄漏到子进程 fd 3/4；bwrap 不关闭任意继承 fd，导致 `invocation_child` 的严格 fd 边界（`fd>2 且 inheritable`）拒绝启动。宿主级修复：以 `os.closerange(3, 4096)` 包装启动 preflight/run（不弱化沙箱安全边界）。`r119pf3-preflight` 因此 `ready`：全 section 通过、`pool:auto` 对入口 HTTP 200、报告零泄漏、web_search live。

## r119 fresh Luna/max: successful generation blocked by a leak-audit false positive

- 真实 `gpt-5.6-luna/max`、time-only 5,400 秒/turn。模型实际成功：25 tool call、999,431 tokens、最终 `finish`（"Complete two-file Pixiv candidate…static validation passed"）；中间过程扫描对 `20171`/`127.0.0.1`/真实仓库路径/历史轮次标识全 0，且模型全程未调用 web_search。
- 但权威投影为 `ProviderFailure`、`generation_failure=provider_turn/model_visible_leakage`，且 telemetry 被误判 incomplete（tool_calls/tokens 显示 0）。根因是宿主 model-visibility leak 审计误报：候选通过 exec/code-mode wire 读取的可信 `read_reference_file` 参考源码（`platform_helpers.py` 内含形参名 `authorization: ExecutionFence`、`self.authorization = authorization`）被 `credential_assignment` 启发式当作凭据；本应由 trusted-source 豁免的这些结果因 provenance 匹配失败落入 strict 扫描，产生 4 处误报。非模型质量、非 web_search、非泄漏。

## v48 after r119: rollout custom-output provenance fix

- `_split_rollout_custom_output` 之前只识别"单个 text 块内含 JSON 列表"的旧形状；而真实 Codex 0.147 code-mode 的 `custom_tool_call_output.output` 是"一个非 JSON 前言块 + 每个 MCP 调用一个 JSON dict 块"，导致 `structured=False` 全量落 strict。修复为同时识别 list 与 dict 结果块，逐块按宿主 `mcp_tool_call_end` 的 `{True}` provenance 分流 trusted/strict，其余（前言/无证据块）fail-closed 留 strict。以 r119 真实 rollout 复算：审计从 `passed=false`(4 误报) 转为 `passed=true`(0)。新增两条回归测试（多 dict trusted 通过 + 无证据 dict 仍 strict）。clean-room reference 因生产源码变化升 `webarchiver-site-ai-production-source-snapshot-v48`；完整 `tests/unit/test_site_ai_*.py` 100% 通过。

## r120 fresh Luna/max: end-to-end flow works; candidate rejected at media (pixiv CDN Referer)

- `r120b-preflight` `ready`（reference v48、`pool:auto` 200、零泄漏）。真实 `gpt-5.6-luna/max`：4 logical turns、69 tool call、53 exec、2,956,570 tokens（300,058 uncached）、model elapsed 2,255 秒，telemetry 完整、`generation_failure=None`——leak 误报已消除，全流程（生成→静态验证→冻结 rollback prepare/trial）真正跑通。
- 权威终态 `ValidationStateNoProgress`、`candidate_outcome=failed_with_audited_draft`：候选静态验证通过，但冻结 trial 动态执行以 `InvocationFailed`(stage=trial) 失败；模型 3 次 bounded-repair 复现同一失败，宿主判 `stop_no_progress`。
- report-bound 只读审查候选（2 files/36,633 bytes，router 委托 + lifecycle）质量高：正确的 novels/manga/illustrations 入口形状与 `__NEXT_DATA__` 解析、规范化 9 表 schema（source/author/item/relation/media/membership/cursor/observation/checkpoint）、每表 `statement_timestamp()` 抓取时间、listing→detail→media 管线含签名校验 MIME 与 artifact 存储、去重、有序 tag 关系、分页 cursor/last_page/total/checkpoint、内容哈希 observation 增量、`ensure_crawl_plan` 主动周期评估。
- 宿主复现精确定位失败：listing/detail/extract 均通过，唯 media 阶段对 `i.pximg.net`（pixiv 图床）`ctx.http.get` 未带 `Referer: https://www.pixiv.net/` 返回 **HTTP 403**，候选 `_response_body` 因非 2xx 抛 `CandidateDataError(stage=media,field=status_code)`。此为站点特异热链保护细节。模型未能自修的两个系统性原因：(1) 动态失败反馈被 v63 codec 压成 `InvocationFailed/trial`，丢弃候选自身"值无关"的 stage/field/expected；(2) 虽已开 web_search，模型本轮未用它查 pixiv 图床 Referer 要求。次页 novels 30 items/page（候选误设 page_size=100，非致命）。
- 业务结论 **REJECT / 可修复**：非模型能力或时间不足。下一步站点无关改进方向：把候选自身"值无关" `CandidateDataError`(stage/field/expected 形状、observed 类型) 经严格 schema 校验后安全投影给模型以支持动态自修；并在 guide 提示遇到 CDN/媒体 非 2xx 可用 web_search 查站点必需请求头。approved knowledge 未变，`candidate_topics=[]` 无晋升，数据库与四角色 cleanup ready。

## v69/v123/v49 before r121: single-round dynamic feedback + real media-fetch obligation

- owner 澄清"零泄漏"专指跨轮次/宿主秘密，不含"单次流程内候选自身产生的真实报错"。据此把 v63 的动态失败全量剪裁改为：候选本轮异常链（type+message）与宿主已验证的候选代码帧（role/path/line/function，绑定冻结树）随修复反馈回传，供模型自修。宿主侧仍逐层设防：`ctx.db` 失败只走固定 DB 词表、绝不经通用链泄漏 SQL/参数/SQLSTATE/error_kind/origin（child 与 supervisor 双重 gate）；回传前对异常消息清洗基础设施坐标（loopback endpoint、宿主绝对路径、凭据式赋值，凭据不确定则整条丢弃）；帧经 canonical codec 复核角色序列与去重，任何篡改只丢弃附加细节不崩溃。诊断编码超预算时按 helper→frames→candidate_error 顺序整体降级。
- 诊断链路：`invocation_child._failure_response` 附 `exception_chain`（非 DatabaseRpcError 才附）；`invocation_supervisor` 新增 `InvocationCandidateError` 与 `_parse_candidate_exception_chain`（error_code 非空即 gate 掉）；`validation_feedback_codec` 的 invocation 诊断支持并严格校验 `candidate_error`/`frames`；`workflow_runner._bounded_feedback` 组装并对篡改 fail-soft 回退。
- prompt 升 `site-ai-agent-fresh-v69`（fresh codex 8,898 chars，bound 提到 9,000）：修复角色改述为"从 symptom 帧与最内层错误锚定，在当前候选确认原因"；新增探索义务"对每类将持久化的媒体，先实际抓取一个代表性样本——请求头/热链要求只有真实抓取才会暴露"。guide 升 `site-ai-generation-guide-v123`：content topic 增补"媒体/CDN 常有热链保护，可能需 Referer/会话头；对 HTTP 非 2xx 以证据解决请求形状（可用 Web Search 查站点文档），不得当作缺失"。`VALIDATION_REVISION_POLICY` 同步为新反馈语义并允许"用 fetch_live_url 证明必需请求头"。
- 固定 model-visible 输入对目标站点/主题/代理坐标/历史轮次仍零泄露（`test_model_visible_static_guidance_is_target_neutral_and_bounded` 通过）；完整 `tests/unit/test_site_ai_*.py` 100% 通过，含新增反馈回归。生产源码变化使 clean-room reference 升 `webarchiver-site-ai-production-source-snapshot-v49`。下一轮 fresh `r121-preflight`/`r121` 仍固定 `gpt-5.6-luna/max`、time-only 5,400 秒/turn、fd-clean 启动。

## r121 fresh Luna/max: premature seal → audited refusal (model variance)

- `r121-preflight` ready（reference v49、`pool:auto` 200、零泄漏）。真实 `gpt-5.6-luna/max`：1 turn、20 tool call、589,145 tokens、model elapsed 573 秒，telemetry 完整、`generation_failure=None`。终态 `status=complete`、workflow `refused`、`candidate_outcome=refused_with_audited_draft`。
- 模型在仅写出 294 字节骨架（lifecycle.py 146B + router.py 148B）时就 `validate_candidate` 成功封存了树，随后自评"封存了非功能骨架、无法再补齐 fetching/parsing/persistence/pagination/checkpointing"，据 refuse 条件主动拒绝。中间过程扫描零泄露；本轮未用 web_search、未真正抓媒体，因此没有进入 trial，未能检验 r121 引入的动态反馈改进。
- 这与 r120（同档位构建了完整候选）对比说明是模型行为方差 + 一个真实陷阱：静态 `validate_candidate` 成功即不可逆封存，但只校验结构、不校验功能完备，结构合法的空骨架会被误封。业务 REJECT（refuse）。

## v70 before r122: irreversible-seal guard

- 主 prompt 升 `site-ai-agent-fresh-v70`（codex 9,097 chars，bound 提到 9,200）：在 validate_candidate 处新增站点无关澄清"只校验结构、成功即不可逆封存；先实现完整 fetch/parse/persist/verify/paginate/checkpoint 再验证，绝不封存骨架"，直指 r121 的过早封存陷阱。生产源码变化使 reference 升 `webarchiver-site-ai-production-source-snapshot-v50`。prompts/reference/泄漏扫描测试通过。下一轮 fresh `r122-preflight`/`r122` 仍固定 `gpt-5.6-luna/max`、time-only 5,400 秒/turn、fd-clean 启动。

## r122 fresh Luna/max: blocked by a second leak-audit false positive (url_userinfo)

- `r122-preflight` ready（reference v50）。真实 `gpt-5.6-luna/max` 运行约 2,272 秒、审计覆盖 694,586 个 model-visible 字符（模型确有大量实作），但权威投影再次为 `ProviderFailure`、`generation_failure=provider_turn/model_visible_leakage`、usage/telemetry 因审计中止显示为 0。
- 复现定位：唯一违规是 `url_userinfo`（1 处），命中一个 `custom_tool_call_output` 里的 **Codex CLI 文档占位串** `plugin://<plugin-name>@<marketplace-name>`（"app://<connector-id> or plugin://..."）。这是 CLI 通用文档模板、非目标/代理/历史轮次内容，属误报。
- 根因：`_URL_USERINFO_RE` 把任意 `scheme://…@` 判为 userinfo 泄漏。修复为要求 authority 不含尖括号占位（真实凭据 URL 的 `user:pass@host` 不含 `<>`），`[^/\s]+@` → `[^/\s<>]+@`。以 r122 真实 rollout 复算审计从 `passed=false` 转 `passed=true`；真实 `scheme://user:pass@host` 仍被拦。新增回归测试。reference 升 `webarchiver-site-ai-production-source-snapshot-v51`。
- 属基础设施误报、非模型质量；r122 未能进入 trial/审阅。下一轮 fresh `r123` 同档位重跑。

## r123 fresh Luna/max: audited draft stopped after validation made no progress

- fresh `r123-preflight` 已达到 `ready`；正式 `r123` 继续严格绑定 `gpt-5.6-luna/max` 与每 logical turn 5,400 秒的 time-only 合同。安全投影记录 2 turns、50 次工具调用（其中 39 次 exec）、2,271,380 total tokens（348,564 uncached），model elapsed 2,980.751956 秒。
- 权威终态为 `status=failed`、`candidate_outcome=failed_with_audited_draft`、`failure=validation_no_progress`。report-bound canonical feedback 将最终动态失败定位在 `run` 的 listing 路径：`SiteDataError` 依次来自 `lifecycle.py` 的 `_get → _response → _data_error`，消息仅保留值无关的 `listing`；第二 turn 的小修没有改变该症状。同轮另有三次后继 live URL 请求为 `live_fetch_target_blocked`，这是独立探索缺口，不是已证明的最终 listing 根因。当前证据不能把失败归结为模型档位或时间不足。
- 数据库和 owner/app/data/control 四角色 cleanup 均为 `ready`；candidate knowledge 为 0 topics，没有跨轮晋升。r123 已结束且其 artifact 不覆盖、不复用；首个业务 ACCEPT 前仍不启动模型/effort 矩阵。

## r124 前通用修复门槛：请求头、证据约束跨域与 authoring FD 隔离

- `fetch_live_url` 需要站点无关、严格有界的 `request_headers`：限制头数量、名称、单值与总字节，拒绝认证、代理认证、Cookie、Host 及 hop-by-hop 等敏感头；审计只记录允许的头名而不记录值。这样模型才能对媒体/CDN 等请求做真实的请求头 A/B 验证，而无需在 prompt 写入任何目标站点配方。
- 后继 API/CDN 地址必须来自本轮已成功抓取内容中的可验证证据，并继续经过 all-answers-public、SSRF fail-closed 和重定向逐跳校验；不得把三次 `live_fetch_target_blocked` 简化为关闭 public-target gate，也不得形成任意 URL 跳板。当前工具仅以 prompt 表达这项来源约束，宿主尚未强制 provenance；三次阻断实际来自 public-DNS 判定，需分别闭合 DNS 稳定性与来源绑定。
- 已确认 Codex authoring `Popen` 会通过 `pass_fds` 继承 package asset 的 O_RDWR regular lock fd；模型可从 `/proc/self/fd` 看到其路径并触碰该对象。必须让模型进程不再持有此 fd，同时保留宿主锁与 owner-kill 语义，并用真实 Codex canary 覆盖路径不可见、对象不可写及正常终止/清理。
- `/tmp/codex-agent-runtime` 的旧 inactive session roots 属卫生项：在 report/audit 导出完成后以精确 marker、no-follow 和非活动校验清理；它不是本轮已证实泄漏，也不单独阻塞 r124。
- 当前结论仍为 **NO-GO**。完成上述通用接口与隔离修复、相关 schema/visibility/audit/SSRF/权限回归及源码冻结后，必须创建全新的 `r124-preflight`；只有 exact-source preflight `ready` 才能运行 fresh `r124`，继续使用 Luna/max 与每 turn 5,400 秒。

## 2026-08-14 r124 前工程轮收尾：验收取证闭环继续收紧，但仍为 NO-GO

- owner 再次确认唯一生成预算为每个 logical Codex turn 5,400 秒；除此不设 token、tool、exec 或其他预算。本工程轮没有创建或运行
  `r124-preflight`，没有调用真实 LLM、运行网络 canary、正式 production acceptance 或 model/effort 矩阵。首个 qualified ACCEPT 前的唯一配置仍冻结为
  `gpt-5.6-luna/max`；Luna 不支持 `ultra`，因此也不存在 Luna/ultra 组合。
- 通用生成输入冻结为 `site-ai-agent-fresh-v74` / `site-ai-generation-guide-v127`，新增按需披露的 `trial-evidence` 指南。Prompt 继续只由代码注入
  target context，不加入目标站点配方、代理坐标或历史轮产物；它要求用真实代表性字节样本验证每类持久化媒体、从有效响应中推导数据结构、压缩冗余并保留抓取时间，
  以及仅在产生可跨站复用的新原则时精简全局笔记。Fresh authoring Web Search 保持 live，validation repair 仍 disabled。
- 新增站点无关 `trial()` evidence manifest：逐入口声明完整主键与语义列，并绑定 text/media/capture/artifact/plan locator；manifest 拒绝 URL、正文值、状态、
  MIME、时间值、digest、SQL 和候选自证布尔。`production_trial_readback` 在同一 exact `SETTLED` 事务内用 tableoid/xmin、完整主键和值 digest 回读；只有
  rollback、`TERMINAL`、backend absent、child reaped 与 cgroup empty 均经宿主确认后，证据 capability 才能一次性消费。
- Host qualification controller 现在要求三个入口各有独立 active plan，并在每个入口执行前后各做一次宿主 probe。Host-only production oracle 已覆盖
  listing/detail/media、请求头 A/B、MIME、图片解码与尺寸、ugoira、packfile、数据库回读及计划路径；这些规则和代理坐标继续从 model-visible reference 物理排除。
- Acceptance source identity 升为 v2，覆盖生产 `src/**/*.py`、migrations、benchmark 与默认 package；新增私有 immutable source snapshot，使用安全复制、
  fsync、只读文件/目录、inventory/root identity 及一次性 cleanup authority。Clean-room reference 升为
  `webarchiver-site-ai-production-source-snapshot-v55`，明确排除 snapshot 实现以及所有 host-only acceptance/oracle 控制文件。
- Production fixture 修复了未定义 guardian proof，并把 business proof 与 oracle proof 拆为不同类型；immutable snapshot runner 仅完成基础接线。由于下列门槛
  尚未闭合，builder 继续以 `_PRODUCTION_FIXTURE_READY = False` 明确 fail closed，不能把局部实现或测试结果解释为 production 可用。
- Referer 根因判断不变：r120 中 Luna/max 未发现媒体热链要求，现有证据更支持旧流程没有强制真实抓取每种媒体样本、工具当时不能传安全有界 headers、动态反馈
  又把具体 media/status 症状压成泛化 trial failure，而不是 model/effort 上限。当前通用媒体实抓义务、受限 request-header A/B 与同轮真实错误链已补齐这一探索面；
  但本轮未运行新候选，故该判断尚未由新的 production canary 证实。
- 当前精确 **NO-GO** 阻塞：native executable authority 尚未实现和接线（至少需绑定 guardian、Python、bwrap、setpriv、dnss，且只能声明覆盖
  controller-configured executables）；parent 尚未独立复核并清理 disposable DB、四角色、roots、PID/cgroup 与 publication inventory；guardian 的异常、EOF、
  signal 路径尚未统一 finally cleanup；candidate failure / platform failure 分类以及 cleanup/seal absence proof 尚未完全闭合；immutable snapshot 尚未真正贯穿
  production fixture/guardian；严格 oracle 还需把 item observed time 绑定相关 response `finished_at`、拒绝重复 AJAX/detail 和无关 text locator、按内容身份计数
  artifact、把每个 plan 精确绑定对应入口 probe，并去掉 source/owner 必须分行的无通用依据约束。真实 host-only Pixiv production canary 尚未运行。
- 定向验证均通过：source-set/source-snapshot/disposable acceptance 60 项，model-reference 排除 57 项，prompt/reference/snapshot/source-set 117 项，
  headers/proxy/helper/MCP 346 项，oracle/readback/manifest/production 54 项；最后 11 个 acceptance/readback/reference/prompt/validation 文件联合运行 303 项，
  100%、exit 0。相关 `py_compile`、Black 与 scoped `git diff --check` 先前均通过；这些组之间存在重叠，不相加作为唯一测试总数。
- owner 要求在本轮完成后停止。因此在此以 **NO-GO** 收尾，不启动下一轮，不创建 preflight，不调用模型，也不运行矩阵；上述未闭合项保留为冻结的待办，
  不以推测或局部测试补签为完成。

## 2026-08-15 architecture reset before r124: remove site-specific acceptance from the core

- owner 复核后否定上一节的方向：`src/webarchiver/site_ai` 只应实现站点无关的生成、工具、运行、验证、候选和知识契约，不能为了一个 Pixiv benchmark 内置目标常量、解析器、业务 oracle、guardian、数据库管理员或多层一次性 proof。上一节列出的 production-fixture 待办不再是 r124 阻塞项，也不得从历史日志恢复。
- Pixiv 的 apex、主题、三个入口和宿主代理坐标已移到独立实验 target；通用 benchmark 只读取一个 `SiteAITarget`。固定 prompt、guide、tool schema、clean-room reference 和 `src/webarchiver/site_ai` 对 `www.pixiv.net`、主题、`pximg`、ugoira 与真实代理坐标扫描零命中。通用 embedded-carrier 解析器继续支持 `__NEXT_DATA__`，因为它是跨站格式能力而非目标配方。
- 旧 formal disposable acceptance 子系统整体退休：Pixiv business oracle、guardian、fixture、executable authority、PostgreSQL admin、transactional readback 与 host qualification controller 当时先缩为不可执行占位，随后在 2026-08-16 清理中连文件删除；这些路径不构成兼容契约。正常 lifecycle 不再接收私有 controller，而是直接完成 supplied-target coverage、trial locator manifest、active-plan 前后复验、settlement observer 和 rollback。真正的 report-bound candidate evaluator 也已移到独立实验 workspace，`src/webarchiver` 对实验代码的反向 import 为零；awaiting-review 候选只交给 benchmark 注入的 evaluator，不自动发布或触发 formal acceptance。
- 实验 source-set 实现移到独立实验 workspace 并升为 `webarchiver-site-ai-experiment-source-set-v4`；核心同名文件当时仅暂留退休占位，随后与其他无消费者文件一并删除。实验实现只绑定真实生成/运行/存储代码和通用扫描，不再在核心中命名某个站点 target。clean-room reference 升为 `webarchiver-site-ai-production-source-snapshot-v59`。
- 通用 prompt 升为 `site-ai-agent-fresh-v75`。Codex/Claude fresh prompt 为 7,656 / 7,633 chars，较 v74 的 9,195 左右减少约 16%；fresh/revision tool hint 为 862 / 791 chars，较 1,387 / 1,368 明显收缩。主 prompt 只保留目标身份、结果完整性、真实媒体字节、失败原子性、运行 API 边界、渐进披露和 finish 顺序；SQL、重试、frontier、媒体变体与 plan 公平性细节继续由 v127 按需 guide 承担。
- 模型矩阵仍不是当前主线：awaiting-review 组合只记录 `pending_host_review`，不再自动调用站点 acceptance。首个真实业务合格候选前继续固定 `gpt-5.6-luna/max` 与每 logical turn 5,400 秒；本工程轮没有创建 `r124-preflight`、调用真实 LLM、运行网络 canary 或启动矩阵。
- 当前选择的清理范围相对工作树基线为 773 additions / 13,956 deletions；核心站点关键字、固定模型输入中的目标/代理字面量和 `src→scripts` 反向依赖扫描均为零。同时修复 invocation child 与 prompt context 当时的 `apex_domain_id` 输入契约。该段曾把它冻结为“只接受正整数”，这是当时状态记录；后续持久化密度决策已明确普通实体 ID 接受对应 PostgreSQL signed 范围，不能从本历史段恢复旧的正数校验。最终 experiment source-set 为 323 files / 5,696,202 bytes，SHA-256 `eb664b27e6227f3a052980063626063d583ced91bd975c70c747522a9521a141`。
- 最终门禁：完整 `tests/unit/test_site_ai_*.py` 运行到 100%、exit 0；应用 import-boundary 与 benchmark/source-set/reference 组合通过；真实 Codex 0.147 permission-profile integration 1 项通过；退休 fixture/admin integration 2 项通过。本轮 39 个生产/新增/聚焦测试文件 Black `--fast --check` 通过；源码树外 compileall 与全工作树 `git diff --check` 通过。测试环境中存在被 Git 忽略的历史/生成 `__pycache__` 与 pyc，本轮未用 `git clean` 或 shell 删除碰触当前脏工作树。下一步只在最终稳定树上创建全新 exact-source r124 preflight；本工程轮未调用真实 LLM、网络 canary 或矩阵。

## 2026-08-16 second architecture reduction: one local experiment workspace and no benchmark core

- 上一节把实验拆到多个临时目录，随后又出现职责重复的工作区；该划分没有真实职责差异。现在唯一活动实验工作区固定为 Git-ignored `local_experiments/site_ai/`，包含最小 real-generation runner、target、Pixiv fixture、local evaluator、source-set、core audit、CLI 和实验测试。旧临时目录已删除，不得再作为实现位置。
- 本地 real-generation harness 从 8,482 行压缩为 739 行，删除旧模型矩阵、formal qualification capability、复杂 receipt、report-bound projection、resolver namespace 和多层 acceptance 编排；仍保留 fresh disposable PostgreSQL、四角色、代理池注入、clean-room reference、真实生产 workflow/Codex 路径、5,400 秒 time-only turn、候选导出、candidate knowledge 导出和清理报告。实验 source-set 升为 `webarchiver-site-ai-local-experiment-source-set-v6`，当前为 311 files / 4,870,057 bytes，SHA-256 `98cdaac410031afa8c34cdf8f49dcde009d980da081010df1ae4f7a4fc60726b`。
- `src/webarchiver/site_ai` 中无生产消费者的 codec benchmark、formal/disposable acceptance、guardian/admin/readback、report-bound review/projection、resolver experiment、trial locator manifest、drift hint 和 hot-path profiler 已连同无行为占位文件一并彻底删除，不保留旧路径或兼容契约；生产一级 Python 源从本轮开始时 83,723 行降到 69,968 行，净减 13,755 行。`invocation_child.py` 虽普通 import 图只显示测试，但由 production supervisor 按精确文件路径启动，因此保留；`knowledge_review.py` 支持用户要求的候选笔记人工审阅和晋升，因此保留。
- tracked `scripts/` 中 Site-AI/codec benchmark 与旧 report review 命令均已删除；唯一保留的 Site-AI 运维脚本是精简后的 `review_site_ai_candidate_knowledge.py`，从 692 行降到 102 行，只执行显式 inspect/promote 与 approved-knowledge CAS。G2 dataset benchmark 和 PostgreSQL persistence benchmark 属其他独立回归/性能主线，不是主线三代码，本轮未迁移或删除。
- production CLI/model visibility 中对旧实验路径、`site-ai-codex-eval` 和 `evaluation.sqlite` 的历史特判已删除，通用 artifact、宿主路径、凭据和跨轮内容检查保留。Prompt/guide 保持 `site-ai-agent-fresh-v76` / `site-ai-generation-guide-v128`，clean-room reference 因源码世代变化升为 `webarchiver-site-ai-production-source-snapshot-v62`；fresh prompt 当前 5,084 chars，repair prompt 2,791 chars。
- 门禁：完整 `tests/unit/test_site_ai_*.py` 再次 100%、exit 0；ignored experiment tests 4 项通过；agent-reference、knowledge-review、application import boundary 和 local layout 定向组合通过；`local_experiments/site_ai/cli.py inspect` 返回 ready，核心目标/代理字面量与 `src→local_experiments` 反向 import 均为零。本轮没有创建 r124 preflight、调用 LLM、运行 Pixiv canary 或启动模型矩阵。
