# Site-AI Codex 真实生成评测与 Prompt 改进记录

最后更新：2026-07-20（live 自主探索评测 r90 与 autonomous prompt v38/guide v33，见 §18.15）

当前开发冻结版本是 `site-ai-agent-autonomous-v38` + `site-ai-generation-guide-v33`。当前主线固定使用本机
Codex CLI、`gpt-5.6-luna/xhigh`，不在单轮内自动换模，也不使用第二个 LLM judge；生产生成是一个连续的
autonomous build 会话，LLM 在同一会话中自主探索、写入、验证和修正，旧的 select/write/repair 阶段只保留为
legacy 兼容测试。`mission` 参数和站点特异 prompt 已移除；主题词只由代码写入结构化 `TARGET CONTEXT.subject_term`，
通用 prompt 对所有网站相同。代理 `http://127.0.0.1:20171` 只进入匿名代理池，模型只能看到 `direct`、`pool:auto`
和不透明 route id。

最新一次真实网站 autonomous build 尝试是 r90（Luna/xhigh，fresh workspace）；它完成了连续探索、codec induction、
文件生成和两次工具层 draft validation，但在 Host 最终确定性复验、staging/live execution 之前被 RTK 对
`/root/.codex/RTK.md` 的审计误报判为失败，因此不能记为完整成功闭环。r91 尚未完成，本文不预写其结果。
synthetic r65 仍是最近的完整成功基准：Luna/high
在独立 fresh evaluation 中用 95.08s、20,642 tokens 和一次 `file_change` 完成一次 supervisor induction、零 LLM induction、
零 validation revision；visible 5/5、holdout 2/2 assert 与 byte-exact round-trip、字段、route specificity/stability 和
staging gate 全部通过。r52--r55
严格按 Luna -> Terra -> Sol 另起 evaluation：r52 暴露 select timeout fallback callback 的参数错误，r53 Luna
在确定性 select fallback 后 author timeout，r54 Terra 已产生 patch 但 author 未收尾，r55 Sol 才成功。它们不是
单 run 自动换模，也没有引入 LLM judge。

r56--r58 随后在固定 BeachAudio 五个 visible 页面上进入真实复杂 repair。r58 共耗时 1507.92s、867,006
reported tokens，五次 validation target 数从 `5→3→3→3→2`；其中一次 168.00s/102,066-token repair 没有
修改文件却消耗 revision。最关键的 deterministic 根因是 `region_49.script` 内分离的 JavaScript 字符串
`<span>`/`<img>` 被误当成实际 DOM shared markup，迫使模型修一个不存在的结构问题。v27/v24 已把 raw-text/
embedded data 排除出 DOM maximality，加入有序 `common_shape`、mask-aware round-trip evidence 和 repair progress
gate。r59 的 v27/v24 synthetic preflight ready，select 成功，但 author 600s 只有 start events、0 tool/0 token，
属于 provider turn stall；r60 只有 BeachAudio preflight ready，尚未发生真实 generation，不能写成成功或失败。

r61--r64 是下一轮独立 fresh Luna/high runs：r61 synthetic v28/v24 成功，r62 BeachAudio v28/v24 在两次
validation revision 后因 repair stall fail-closed，r63 synthetic v29/v25 成功，r64 BeachAudio v29/v25 在 author
turn 前因 prompt budget 超限 fail-closed。r64 的 deterministic audit 为 `prompt_bytes=13,004`、`target_count=6`，
超过 12,000-byte hard cap，未调用 author tool；这不是模板质量或 provider tool-use 失败。v29 的 target-local gate
与 prompt budget gate 已落盘，但 r64 尚未进入 repair，因此其 repair scope 行为仍需后续真实 BeachAudio run 验证。

r65 synthetic v29/v25 再次完整 staging，author budget 仍通过；r66 BeachAudio v29/v25 也通过了 budget（6 targets、
11,356-byte prompt），但 repair 首次修改删除了 codec EOF newline（精确 violation 为
`0.codec.html:delete@43641:43642`）。一次 scope retry 后仍重复该越界变更，程序以
`repair_scope_failure_count=1` fail-closed；没有 validation accepted repair，不能把 r66 评价为模板质量成功或失败。

r67 使用相同 BeachAudio/v29/v25/budget 输入验证 EOF normalization：没有再出现 EOF delete failure，前三个 repair
cycles 最终通过 progress/scope gate 并形成 3 个 accepted validation revisions。第四轮随后发生非 EOF target-scope
`delete@12484:12523`，fresh scope retry 后最终以 `insert@12527:12527` fail-closed；未 staging，不能据此宣称
BeachAudio 模板、字段或 round-trip 质量通过。

r1--r24 与 Prompt v9 的既有结论保留为历史证据；本文件 §15--§17 是当前权威口径。确定性 SWDE/Dragnet、
induction scaling 与顺序不变性仍不调用真实 LLM，且 post-v24 顺序报告已 36/36 hard-gate pass，详见
`docs/codec-dataset-benchmark.md` §14。

## 1. 目标与不可变约束

本轮只评测真实生产生成链路：

`request_generation_for_apex -> generation_workflow -> run_agent_generation -> supervisor -> Codex CLI + MCP -> active-lease draft validation -> review staging`

不可变约束如下：

- 真实 LLM 只用于生成期 authoring，且只通过本机 Codex CLI；生成出的 runtime 代码不得调用 LLM；
- 不使用第二个 LLM judge，也不使用模拟 LLM 评价模板质量；assert、round-trip、字段质量、codec
  fixed point、governance、router、drift 和 holdout 全部由确定性代码判定；
- 最大化所有观测页面的 shared literal：保留稳定 literal，不为未知未来页面提前放松；未来变化作为 drift
  再修复；
- 文本、字段名/字段集合和属性值差异本身不得成为 arm；底层 DOM 不变时必须是 `var`。只有 DOM 结构
  不一致才允许在 `oneof` 与 rich `var` 之间选择；可识别的 DOM 存在/缺失优先 `opt`；
- singleton 不是一个 arm。可识别 singleton 可以冻结为 literal/`opt`，未来改变时报告 drift；
- drift 不得破坏可逆性：未知内容进入 residual，masked source round-trip 仍须无损；
- visible/authoring 页面必须全部 `assert=status=ok` 且 masked round-trip 为 true；holdout 用于诊断泛化和
  repair load，不反向迫使初始模板弱化稳定锚点；
- 每次评测使用隔离的 file SQLite、artifact root、agent run root 和 staging root，不接触生产库或正式包；
- 评测停在 review staging，不执行 promotion。

## 2. 真实 Codex CLI 流程与模型策略

### 2.1 单模型 fresh-run 策略

生产代码允许且只允许：

- 默认：`gpt-5.6-luna/high`；
- Luna 不可用时：另起一个完整 fresh run 使用 `gpt-5.6-terra/high`；
- Terra 也不可用时：再另起一个完整 fresh run 使用 `gpt-5.6-sol/high`。

`fallback_policy.mode=explicit_new_run_only` 且 `automatic_retry=false`。候选严格有序，只允许向后 fresh fallback：
Luna 可选 Terra/Sol，Terra 只可选 Sol，Sol 没有后继。单次 report 从 preflight 到结束始终固定一个模型，
绝不在同一 run 中自动换模。`run_agent_generation` 在 run 开始时解析一次模型，再把该值作为显式参数绑定到每个
select/write/repair/restart turn，防止 turn 之间环境变化导致暗中换模。

r1--r13 固定 Terra；r12/r13 连续没有获得 MCP surface 后，r14 才以新的 evaluation ID 显式 fresh 使用 Sol，
r14--r19 均固定 Sol。最早 Luna BeachAudio 探索 run 在 900 秒内只有 `thread.started/turn.started`，0 item、
0 token、0 tool，因此属于 provider/model 不可用，不能解释为模板失败；该次超时未形成 benchmark report，
只作为未归档的 provider availability 观察，不进入定量比较。

以下 same-model 重试不属于换模：

- `--strict-config` 在 0 event、且仅因本机未知字段失败时，去掉该 flag 原参数重试一次；当前记录字段只有
  `disable_response_storage`；
- resumed Codex turn 没有产生 envelope 时，可用同一模型 fresh session 重试；
- supervisor 的有界协议/空草稿重试使用同一模型 fresh session。

应用层和 profile 都不能覆盖 `model` 或 `model_reasoning_effort`。其余本机 provider、认证、service tier、
feature 和 MCP 配置继续继承，但报告只保存脱敏 fingerprint，不保存敏感配置内容。

### 2.2 CLI 和权限边界

每个 turn 使用 `codex exec --strict-config --output-schema ... --json`，显式设置精确模型和
`model_reasoning_effort="high"`。全局 `approval_policy="never"`；项目 MCP server 单独设置
`default_tools_approval_mode=approve`。MCP secret/value 只经环境传递，argv 只列环境变量名。

select 在只读 scope 中运行；程序验证目标后才创建 repo 外 draft 和 ACTIVE lease。write 只获得 draft
目录的写权限，不通过 `--add-dir` 扩大 writable scope。MCP 查询使用低权限 DB session。Codex 非零退出、
空 envelope、wire 解码失败、完整 Pydantic 契约失败、draft validation 失败均 fail closed。

网络代理不是默认依赖。harness 可显式使用 `http://127.0.0.1:20171` 并同时设置大小写 HTTP(S) 环境变量；
r10 的 `proxy_configured=false`，说明该次 Terra 成功不依赖代理。r16 的 `proxy_configured=true`，代理下 Sol
恢复了 select/write MCP 与 induction，但 local authoring transport/envelope 仍失败；代理改善连接面，不等于
自动解决工作流协议。r17 在相同代理下完成 select、write 和 staging，证明该配置可支持完整链路；单次成功仍不
足以把代理变成默认依赖或把此前 provider/MCP 偶发归因于模板。

## 3. Provider wire、阶段工具和 supervisor

### 3.1 四 scalar wire + 完整安全门

provider-facing schema 固定为四个 scalar：

```json
{"phase":"write","action":"finish","reason":"...","payload_json":"{...}"}
```

程序先要求 `payload_json` 是 JSON object 字符串，拒绝覆盖 `phase/action/reason/payload_json`，再按 action
把 payload 注入 `folder`、`switch_target` 或 `artifacts`，最后运行 `ControlEnvelope` 的完整 Pydantic
validation。provider schema 变浅只是避免嵌套 structured-output 的病态延迟，不会放松 supervisor gate。

action 也按 turn 收窄：

| phase | provider 允许的 action |
| --- | --- |
| select | `request_folder`、`no_write` |
| write | `finish`、`request_switch`、`request_restart` |
| repair | 仅 `finish` |

r4、r7、r8、r11 都证明完整 gate 会拒绝错误 payload，而不是“尽量兼容”错误输出。

### 3.2 Phase-scoped MCP

当前 v29 保留 v25 建立的 phase-scoped stdio surface，程序按 phase 双重限制，不能通过 meta tool 绕过 executor。r49 的真实
`initialize + tools/list` probe 确认精确工具数：

- select：4 个，包括 evidence bootstrap 与 `list_tools/describe_tool/call_tool`；只允许 count、URL、capture/artifact
  summary、notes 等 evidence，当前 guide 只允许通用 evidence 读取，禁止 induction、authoring 和 bulk HTML；旧版
  `mission` topic 仅作为历史评测记录，不再存在于当前 schema、guide 或 prompt；
- write：9 个，包括 supervisor bootstrap、induction/profile/relation/validate 与 meta tools；
- author：0 个，模型只消费 trusted AUTHOR CONTRACT/BRIEF 并通过 file patch 写 draft；
- repair：0 个，模型只消费 deterministic repair target page 并通过 file patch 写已 authored 文件。

v28 的动态 handoff 也明确写出 author/repair 没有 webarchiver MCP，消除了“surface 为 0、文字却建议按需调用”的
矛盾；r61/r63 的真实 runs 证明该 zero-MCP author path 可成功，r64 则在 budget gate 前停止。

旧 v9 的 author/repair 工具面仅用于解释历史报告，不再代表当前代码。author/repair 完成后均由 supervisor 做完整
确定性验证。

repair 每次都使用 fresh session，handoff 冻结上一份 `scripts/codecs/router/plans/supersedes` 声明，只允许原地
修改已 authored 文件；finish 必须逐字保持同一 artifact declaration。fresh repair 不 resume 旧的巨大 provider
上下文，也不允许 profile/scan/guide/fetch/shell。

### 3.3 有界重试

当前 supervisor 只对可证明安全、没有 authoring progress 的协议/空草稿偶发做一次 fresh retry：

- select 返回 `no_write` 且完成 evidence tool 数为 0：一次 evidence retry；
- select 产生 0-tool 非法完整 envelope：一次 protocol retry；
- initial write 产生非法完整 envelope，且这是唯一 write turn、没有 authoring tool、draft 与 grant baseline
  完全一致：一次 protocol retry；
- write 在 empty draft、零 authoring evidence 时返回 `no_write`：一次 fresh retry；
- repair 产生 0-tool 非法完整 envelope：一次 protocol retry。
- production author 对 deterministic bootstrap 返回 `finish` 但 draft 未发生任何变化：只允许一次 fresh
  full-author retry；再次不改立即报 `author stall`，不再把缺文件伪装成多轮 validation repair。

draft validation revision 是 authoring 后的另一条受限路径，不属于上述空草稿 fresh retry：默认最多两次 revision，
超限后撤销 lease 并 fail closed。每次失败都保存 `validation-attempt-N.json`，记录完整 report、bytes、SHA-256
和 repair target 数量；下一轮 repair 只序列化统一的 bounded targets。

所有失败 turn 的 tools、tokens、events 和错误类型都聚合进 audit/agent metrics。重试不是“失败就再来”，
一旦 draft 有文件、调用过 induction/file change 等 authoring tool，或 repair lineage 已确定，就不会用空草稿
路径掩盖错误。

### 3.4 显式一次性 `request_restart`

r16 已成功归纳并落盘 codec，但本地 edit transport 失效；模型随后误用需要新 target 的
`request_switch`，且给出空 `switch_target`，程序正确拒绝。initial-write protocol retry 也不能覆盖这种情况，
因为 draft 已变化且 induction 已发生。

因此 write wire 新增显式 `request_restart`，只用于“target 正确、同一 draft 内的本地 authoring transport
失败”：

- action 仅 write phase 可用，`payload_json` 必须严格为 `{}`；
- 最多一次，计入 `write_restart_count`；第二次 fail closed；
- lease、folder、draft 和 run-pinned model 全部不变，只清除 session 并 fresh continuation；
- grant baseline 中原有文件必须逐字未改且未缺失，否则拒绝 restart；
- 新产生的 codec 保留并复用，restart prompt 明确禁止再次 `induce_page_codec`/`merge_page_codecs`；
- fresh continuation 只补缺失 crawler/router/plans，验证现有 draft-relative codec 后 finish；
- `request_switch` 仍只表示 target 错误，会走不同 scope 的 revoke/discard/grant 流程。

这不是自动猜测 transport 错误，也不是任意 checkpoint resume；模型必须显式请求，程序再验证 baseline、lease、
次数和 codec lineage。

### 3.5 Stored record address 唯一性 hard gate

r17 的 `a_title_5` 证明仅在 runtime 报 repeated-value drift 还不够：LLM 不应把可共现的多个 DOM 地址写进同一个
stored field。生成期现新增确定性 hard gate，按 extractor 的真实 record address 枚举 active stored writes：

- root hole 是普通 key；iterator item 形如 `$.items[].leaf`；opt/oneof 子记录形如 `$.block.leaf`；
  `kind=scope` 对 record 透明合并；
- opaque、volatile、default、derive、非 deep/extract scope 和 iterator separator 不产生 active stored write；
- 不同 oneof arms 互斥，因此可以复用同一 nested address；同 arm、普通 siblings、透明 scope 内重复一律拒绝；
- embedded JSON projection 与普通 hole 写到同一 record address 也属于碰撞。

codec tool 在 `stage=stored_addresses` fail closed；draft validation 同样在历史页面 assert 之前拒绝。给模型看的
compact issue 不超过 300 chars，只展示少量代表地址、count 和结构位置；结构化 repair payload 最多携带 64 个完整
address targets，避免 r17 这类 27-address 问题只修提示中的前几项。revision 只允许 semantic repair，禁止重新
induction 或改动无关 literal：若全样本证明确实相等，保留一个 stored source，后续位置改用各自唯一的
`derive identity`；否则必须改成独立 stored vars。runtime 的 `equal/repeated_field_values_differ` 仍保留为旧
codec/未来 drift 的安全网；authoring hard gate 与 runtime residual 各自解决“防止新错误进入 staging”和“既有
错误不得丢内容”两个不同问题。

把 r17 原 governed codec 交给新 validator，只读检测到 27 个 duplicate addresses、共 30 个 extra writes；
compact issue 为 286 chars，structured repair targets 一次覆盖 27/27。因此 `a_title_5` 不是孤立命名偶发，而是
旧 authoring 允许的系统性地址碰撞。该检查发生在页面 validation 前；r18 未到 write，r19 最终以 0 collision
通过并进入 staging。

### 3.6 Remaining exact-equality finish gate

地址唯一只能保证“每个地址单独存”，不能保证模型保留 induction 已证明的 equality。draft validation 现在对每个
codec 的历史样本在副本上重跑 deterministic collapse，只收集原 codec 尚未表达、collapse 新提议的直接
`source -> target`；存在任一 target 就 fail closed，不能 finish。

compact issue 仍限制在 300 chars；结构化 repair handoff 最多携带 64 个精确 source/target 及总数，要求保留 earlier
stored source、把每个 later target 改为唯一名 identity derive，禁止 re-induction 和 literal edits。r19 原 codec 在
该 gate 下得到 32 个直接 targets；旧 pairwise 统计中的 35 包含传递 pair，不能作为 repair 数。修复后同一
validation 会重新计算，只有 remaining targets 清零才允许 staging。

## 4. Prompt v9、Guide v9 与渐进式披露（历史）

### 4.1 冻结文本

源码：`src/webarchiver/site_ai/agent_prompts.py`、`src/webarchiver/site_ai/generation_guide.py`。

| 内容 | chars | SHA-256 |
| --- | ---: | --- |
| static select | 1004 | `b0ab1a11539c62536d15836bc66aa189ac4771ee16cd4f53cb0a99d26a4fe8e1` |
| static write | 2022 | `cfff7542254f1eabad09417b4f7f99ad22991aa988d8230405e9f4f1a9ab2504` |
| 六个 Guide v9 正文合计 | 4544 | 按 topic 渐进披露，不常驻 prompt |

旧 monolithic select+write 为 5722 chars；Prompt v8 static select+write 为 2932 chars，减少 48.8%；Prompt v9
只给 select 增加 94 chars，当前总计 3026 chars，仍减少 47.1%，write 未改。r10 加入
supervisor context/handoff 后的实际 prompts 为 select 1130 chars、write 2465 chars，合计 3595 chars。
r10 正常路径只读了 package/codec/finish 三个 guide。

r17 的 select 仍为 1130 chars，write 因 restart 边界 handoff 增至 2672 chars，合计 3802 chars，只比 r10 多
207 chars；但 total tokens 从 1.03M 增至 3.60M。该差异主要来自 write 中更长的工具探索/验证和 provider 行为，
不能用 5.8% 的 prompt chars 增长解释，也不能据此继续盲删常驻意图。

r19 的 Prompt v9 actual select/write 为 1267/2680 chars，合计 3947；它用 1 次 direct evidence 完成 select，
最终 total tokens 为 1.29M。相较 r17，prompt chars 只增加 3.8%，total tokens 却减少 64.2%；再次说明真正成本
来自 turn/tool/context 轨迹，不是固定 prompt 字符本身。

总 token 不能用 static prompt chars 推断。Codex 系统上下文、resumed context、tool descriptions 和工具结果
远大于固定 prompt；r10 的 3595 prompt chars 最终对应 1,032,413 total tokens。

### 4.2 v8 -> v9 常驻意图

select 只决定 recurring stored pages 是否值得生成 package；证据充分后必须立即停止，不得归纳 codec、设计文件
或探索仓库。

write 常驻以下不可省略语义：

- 最大化 shared literal，不为未来假设弱化观测稳定锚点；
- rich var 中若重复出现共同 markup，说明模板不最大，必须把可分结构提升回 literal/`opt`；
- 字段/属性值差异永远是 var；字段不同或字段缺失本身绝不是 arm 证据；
- 只有重复、互不兼容的 DOM 形态才可形成 `oneof`；singleton 不建 arm；
- authoring 页面全部 assert/round-trip 后才能 finish；
- 精确 author `N.py/N.codec.html/router.py`，保持 append-only 和 supersedes lineage；
- runtime 确定性且不调用 LLM。

Prompt v9 不改变上述模板语义，只把 r18 暴露的 select 首跳变成可执行命令：先调用 handoff 指定的 direct bounded
evidence bootstrap，再决定 target；深入证据仍按需走 meta tools。具体工具名只在 supervisor handoff 出现，static
prompt 只说“named in the handoff”，避免重复常驻名称。

Guide v8 把 stored-address 唯一性、collision 后的 semantic rename 和 identity derive 前置给模型；Guide v9
再用 18 chars 的净增量明确：induction 已自动冻结 scope-safe full-sample equality，模型必须保留这些 derives，
只在结构/字段编辑后扫描 remaining pairs。当前 codec topic 为 2340 chars，SHA-256
`8e6061f153f1a9697826839534adf8bbb9f1e8c650128525bc2975ed1d4d106e`；其余五个 topic 和 static prompt 未改。
完整 `generation_guide.py` SHA-256 为
`13726e2a9c293513ec246fbdbb5cfe64263bf11eae8201507aef75931cb2faa5`。

### 4.3 Guide v7 -> v9 的关键改进

Guide v7 把 generic rich boundary 的完成条件改成可执行硬语义：每个被 semantic review 列出的
`region_N` 必须消失。

- 可分 markup：恢复 shared literal/`opt`，提取可命名 leaves；
- focused evidence 证明不可分：保留一个 rich var，但必须依据相邻 label/context 改成语义名称；
- 不允许以“不可分”为理由留下 generic `region_N`；
- 同样本 equal pair 且 source 在前时，可用确定性 `derive identity` 折叠重复值；未来不等时作为 drift。

r9 的 repair 修好了 `region_7`，却把 `region_6` 判为不可分后保留 generic 名，因此最终 validation 失败。
v7 正是针对这个失败收紧；r10 在首次 write 内就消除了全部 semantic targets，未触发 repair。

Guide v8 再补一个生成期不变量：同一 record scope 中可共现的每个 stored hole 必须使用唯一 semantic field；
只有互斥 oneof arms 可以复用同一 nested address。它针对 r17 的重复地址，而不是要求字段值相同：不同 DOM
地址即使当前观测值偶然相等，也应使用不同字段；真正的全样本 equality 只能按既有 relation/derive 规则显式折叠。

Guide v9 与 production collapse 对齐：初始 induction 中已有的 identity derives 是确定性证据，不得被 LLM 展开
回多个 stored fields；只有模型后续结构/字段编辑新产生的 remaining exact-equal pairs 才需要 relation scan。

### 4.4 Compact/focused hole profile

默认 profile 不再返回每个 hole 的完整 values，而返回 bounded overview：presence、重复、volatile 候选、plain
generic 候选、markup 候选及分页 offset。markup 一页最多 12 个候选；focused mode 最多请求 12 个精确字段，
才返回每个字段的最多 3 个 bounded values、shape/common tags 和相邻 literal context。

r4 到 r5 的同一 BeachAudio profile payload 实测由 63,966 chars 降到 4,074 chars，减少 93.6%。单元测试还
要求含 22 holes/15 markup candidates 的首个 compact page 小于 7000 serialized chars。这样保留了 LLM
判断 rich boundary 所需证据，但不让完整 HTML 常驻 repair context。

## 5. `output_path`：一次归纳、原子落盘和路径安全

`induce_page_codec(capture_ids, output_path="N.codec.html")` 在 active write draft 中直接原子写出 codec，
返回 `codec_path/codec_sha256/codec_chars` 和结构摘要，不在 MCP response 内联大型 codec。后续 profile、
relation、validate 都使用 draft-relative `codec_path`。

安全边界：

- 仅 write phase 且 active draft 可用；
- 只接受相对 `.codec.html` 路径，拒绝绝对路径和 `..`；
- 默认拒绝覆盖；只有显式 `overwrite=true` 才替换；
- draft root、每一级 parent 和目标均用 dirfd + `O_NOFOLLOW` 检查；
- temp file 使用 `O_CREAT|O_EXCL|O_NOFOLLOW`，写入后 `fsync`；
- 首次创建使用 hard-link 落位，覆盖使用同目录 `os.replace`，最后 `fsync(parent)`；
- symlink、目录替换和检查后父目录被换成 symlink 的 TOCTOU 竞态均有回归。

这既减少 token，也把“生成内容”和“写到哪里”分离：模型只能给 draft-relative 名称，程序掌握实际 root 和
原子写边界。

## 6. 最大模板归纳、N-way 与顺序确定性

默认 `induce()` 已切换为一个 unified codec，不再依赖 single-link 聚类来暴露多个 page type：

1. 每页只 canonicalize/tokenize 一次；
2. 按页面内容生成 canonical 顺序，canonical 第一页从全 literal slot stream 开始；
3. 后续页面逐页精确合并，只单调地把已证实差异放松成 var/opt/iter/结构候选；
4. 低 edit-distance 走 bounded Myers，稀疏匹配走精确 Hunt-Szymanski，dense/high-D 超预算时退回历史精确
   matcher，再进入同一 certification；
5. k>2 启用 N-way dense rich-gap refinement、label/value keyed rows、同 gap 多 keyed rows、optional
   labeled rows，以及 rich gap 与右侧稳定 keyed anchor 的联合替换；
6. 重复且互不兼容的 DOM 家族可变成局部/根部 oneof；字段值变化、存在性变化和 singleton 不会制造 arm；
7. 所有候选必须经过 raw/serialized self-consistency、governance、全样本 assert 和 round-trip 认证。

因此不能声称严格 `O(N)`。典型同模板页的 edit distance 小，逐页合并接近线性；精确 fallback、递归候选构建
和全历史认证仍保留旧方法的最坏复杂路径。性能优化不能以更粗模板或跳过认证换取表面线性。

复杂度符号需按 matcher 区分：一次两序列对齐中 `N/M` 是左右 token 数，`D` 是 edit distance，`R` 是相等
alignment-key 对数，`L` 是当前 LCS 长度；整个 checkpoint 的页面数另记 `H`。bounded Myers 的典型时间为
`O((N+M)D)`、trace/backtrack memory 为 `O(D²)`；Hunt-Szymanski 的稀疏路径接近
`O(N+M+R log L)`。多页总成本还要乘逐页 merge，并加候选 certification 对全部 `H` 页的重放，因此不能只看
matcher 公式就宣称整套 induction 严格线性。

顺序确定性不是依靠 arrival order：4 页全排列测试 24/24 得到完全相同 codec 文本和语义；更大的
20/30/40 页、2/3/4 form 合成规模测试也在固定乱序下保持 codec、field signature 和 fixed point 一致。
真实 SWDE 顺序 benchmark 进一步覆盖 BeachAudio、Newegg、ESPN、Wiki 四站，k=`2/5/10`，每行执行
original/reverse/seeded-shuffle 三种顺序：12/12 rows exact codec sequence bytes/SHA 相等，36/36 order runs
全部通过 compile、text/semantic fixed point、governance、unified single codec、zero drift、masked round-trip、
sample count 和 no-unexpected-form hard gates。报告 wall `429.81s`，其中 production inducer call 合计
`422.50s`，`uses_real_llm=false`。

这已经证明归纳算法对真实 SWDE 输入 multiset 的字节级顺序不变性；它仍不能替代真实 Codex authoring 的逆序
fresh run，因为 LLM 还会决定字段语义名、文件内容和控制 envelope。

最新 BeachAudio N-way 趋势报告：
`.artifacts/codec-benchmark/induction-beachaudio-nway-final-v2.json`。

| k | production induction | literal bytes | mapped strict micro-F1 | unified/forms | 相邻时间增长 |
| ---: | ---: | ---: | ---: | --- | ---: |
| 2 | 0.389s | 45,386 | 1.000 | 1 codec / 0 | n/a |
| 5 | 1.841s | 36,403 | 1.000 | 1 codec / 0 | 4.731x（页数 2.5x） |
| 10 | 3.409s | 36,354 | 0.989 | 1 codec / 0 | 1.852x |
| 20 | 6.757s | 30,026 | 0.784 | 1 codec / 0 | 1.982x |

四档 production/legacy 双方独立 hard gates 均通过，production 始终是一个 unified codec、0 form、100%
strict page coverage。k=5→10 和 10→20 基本随页面数同比增长；k=2→5 有固定/N-way 启动成本。该单站最新
报告的 production 总时间仍高于 legacy（total speedup `0.707x`），所以不能宣称新方法在每个站点、每个 k
都更快。它的优势是统一最大模板、顺序确定性和大 k 趋势；剩余目标是在不改语义的前提下减少认证固定开销。

最新四站 paired scaling 报告为
`.artifacts/codec-benchmark/report-induction-current-k2-k5-k10.json`。12/12 production/legacy pairs 的双方
独立 hard gates 全过；由于两侧契约分别是 clustered multi-codec 与 unified single-codec，codec digest 只作
诊断，不要求相同。

| k | legacy 总时间 | production 总时间 | production speedup |
| ---: | ---: | ---: | ---: |
| 2 | 8.971s | 7.254s | 1.237x |
| 5 | 34.327s | 11.677s | 2.940x |
| 10 | 111.231s | 23.156s | 4.804x |

三档合计 `154.530s -> 42.088s`，正式 paired speedup `3.672x`；68 页 production strict coverage、zero-drift
run rate 和 round-trip 均为 100%，始终一个 unified codec。aggregate 加速主要来自 Wiki：k=5/k=10 为
`6.13x/10.37x`。小站并非逐项更快：BeachAudio 为 `0.529x/0.552x`、Newegg
`0.860x/0.886x`、ESPN `0.517x/0.487x`。因此只能宣称四站总量和 Wiki 热点显著更快，不能宣称每站
k>=5 都优于 legacy。

### 6.1 oneof/var 边界与 separator iterator

程序在证据充分时自动决定：相同 DOM 的值差异为 var，子序列式存在/缺失为 opt，至少两个重复且互不兼容的
DOM 家族才形成 oneof。结构证据不足时不会每页建 form，而是保留一个可逆 rich var，并把精简
`structural_decisions` 交给 authoring agent；agent 也只能在 DOM 结构不一致时决定 arm/var，字段差异不得作为
arm。`page_type` 没有特殊语义，只是 oneof/form 的表现，不需要额外路由概念。

iterator 的间隔使用显式 `{{#separator}}...{{/separator}}`，语义为 `item (separator item)*`。固定
`A B A B A` 可归纳为 item=`A`、separator=`B`；若 `B` 携带与 item 配对的字段，则保持 item=`AB`；同时出现
`ABAB` 与 `ABABA` 时，前者的 trailing `B` 会阻止误套 separator，结果为 `iter(AB) + optional(A)`。codec、
render、extract、round-trip、缺失/尾随 drift 和 item 内 oneof 均有确定性回归。

### 6.2 Deterministic exact-equality identity collapse

production `induce()` 现在在 unified template 完成后、同一次 induction 内确定性折叠 exact-equal stored leaves。
这不是按字段名或语义猜测；只有同时满足以下证据才把模板顺序更后的 target 改为唯一名 `identity` derive：

- source/target 位于同一可执行 record scope，source 在模板中先出现，target 字段名全局唯一；
- 所有输入页先用未修改模板 clean extract；scope 至少覆盖 2 页；
- 每个可用 scope instance 中两列都存在、非空、byte-exact 相等，并且跨样本/instance 实际发生过变化；
- volatile/default/opaque/embedded、容器、互斥 oneof arm 和不兼容嵌套 scope 不参与。

collapse 不改 literal、DOM 结构、字段名或 induction 次数，只把 later hole 从 stored 改为
`derive=["identity",{"field":"source"}]`；修改后训练页再次 assert，失败则只回滚 proposed derives。未来页面
不再相等时明确报告 `derive/derive_mismatch`，差异进入 residual，byte round-trip 仍无损。这正对应“观测到的
稳定等式可以冻结，未来变化再 drift”，同时避免仅因常量巧合折叠两个不同语义字段。

新四站顺序报告
`.artifacts/codec-benchmark/order-invariance-swde-4sites-k2-k5-k10-identity-collapse.json` 仍为 12/12 rows exact
codec、36/36 hard gates，wall `249.708s`，无 LLM/网络。该 wall 与旧 429.81s 不是隔离的前后性能实验；同 seed
BeachAudio k=5 的隔离测量为 `1.685 -> 2.009s/run`，新增两次线性 assert 带来 19.2% 开销，页面阶数仍为
`O(H)` 附加项。

对 r19 final codec 的内存重评折叠 32 个 derives，stored fields `166 -> 134`；visible 仍 5/5 ok+RT，holdout
0200 ok+RT，0238 变为 1 个显式 drift 且 RT=true。该 after 没有持久化 report，因此 codec SHA、literal/hole、
TP/FP/FN、overcapture 和 duplicate-value 指标不能猜测；r19 原报告仍代表真实 LLM 当时实际 staging 的 artifact。

## 7. Residual、round-trip、浏览器不变性与 drift hint

### 7.1 Residual 修复后的正确结论

旧文档把稳定 terminal suffix 误写成 residual 丢失问题，现已不成立。当前 matcher 同遍生成 residual：

- absent optional 跳过的未知内容会记录为 residual，同时仍报告结构 drift；
- 相邻多个 absent optionals 只记录未知片段一次；
- BeachAudio 0238 风格的 optional description 缺失已由 round-trip false 修复为 true；
- terminal codec newline 的替换不会把稳定 suffix 计为 inserted unexplained bytes；
- singleton 未来变化的聚焦回归可以同时报告 drift 并靠 residual 保持 masked byte round-trip。

r10 的 visible 5/5、holdout 2/2 round-trip 全部通过，0238 也通过。residual 仍是质量信号而非忽略器：r10
每页约 19--22 个 residual ops，inserted ratio 约 19.7%--23.6%，均标记存在 unexplained residual。
这不代表内容丢失，但说明 source spelling/canonicalization 或尚未结构化的区域仍多，后续应继续细分来源，不能
只因 round-trip 为 true 就认为模板已无改进空间。

新 benchmark 已把 residual 分成 declared/unexplained bytes，并新增 `all_status_round_trip`，不再只统计
`status=ok` 的 eligible 页。完整 SWDE k=5 heldout 共 48 页：14 ok、28 drift、6 route mismatch。旧兼容指标
显示 eligible RT `14/14`；初次 all-status measurement 暴露 drift `0/28`。修复后同配置报告
`.artifacts/codec-benchmark/report-current-k5-dev8-test12-dragnet8-drift-rt-fixed.json` 为：

| status | checked | 修复前 passed | 修复后 passed |
| --- | ---: | ---: | ---: |
| ok | 14 | 14 | 14 |
| drift | 28 | 0 | 28 |
| route mismatch | 6 | 0 | 0 |

修复只补局部 residual：missing literal 对应的 rendered 删除、optional child 未消费 tail、iterator 未识别
prefix/tail 等；没有整页快照、`SequenceMatcher` 或放松 anchor fallback。四站 codec SHA、status counts、
drift item/reason 和字段指标逐项不变，说明 `0/28 -> 28/28` 没有通过改变模板或隐藏 drift 获得。
route mismatch 没有匹配模板，本轮不是目标，继续单独报告为 `0/6`。

fixed report 的 test residual breakdown 为 declared bytes `0`、unexplained bytes `357,525`，48/48 页面都
存在 unexplained residual。四站 unexplained byte ratio mean 分别为 BeachAudio `22.68%`、Newegg
`9.93%`、ESPN `1.65%`、Wiki `2.31%`。unexplained bytes 增加是把此前遗漏的局部差异显式记账；它是模板
精细度信号，不是 round-trip 失败。

r17 又覆盖了不同边界：同一 record scope 重复引用同一 stored field，但页面三处值不相等。旧逻辑逐次覆盖
record，同时按每次 observed 长度推进 rendered 坐标，最终 render 却只能使用最后一个统一值，导致 residual span
越界。当前实现锁定 scope 内统一 render 值，后续不同值进入局部 residual，并报告
`equal/repeated_field_values_differ`；它不会把字段差异误建成 arm，也不会静默覆盖后假装 ok。

### 7.2 渲染不变变化

离线 Chromium oracle 覆盖属性顺序、单双引号、合法无引号和 whitespace 变化，同时检查：

- codec assert zero drift、record 语义一致、masked source round-trip；
- canonical DOM、innerText、关键属性、computed style 和截图 SHA；
- 稳定 CSS literal 被改动必须 fail closed，且 style/截图确实改变。

因此“对渲染不变的 HTML 拼写变化不敏感”不是只比较字符串；source、DOM、样式和截图都有确定性 oracle。

### 7.3 给未来 LLM/human repair 的最小 drift 提示

`drift_hint` 完全由确定性代码生成，不调用也不模拟 LLM。它只包含
`kind/reason/field/expected/observed`、重复计数、最小修复边界和历史重放要求；完整 drift 仍保存在
`drift` 或 `drift_ref` sidecar。

- hard limit：300 chars；
- 专项 corpus：p50 247、p95 298、max 300；
- 24 种 evidence 排列得到相同 hint 和 SHA；
- 230 条 drift 可写 full-fidelity sidecar；
- hint 不判断 arm/var、不自动放松锚点，只要求修复列出的 mismatch 并重跑 assert/历史 round-trip。

## 8. 确定性评测口径

真实 harness 是 `scripts/benchmark_site_ai_codex.py`。默认只做 preflight，只有显式 `--run` 才调用 Codex；
harness 调用生产 service，`GenerationRecorder` 只观察和收集脱敏 telemetry，不替换生成逻辑。

每次 report 至少记录：

- dataset、visible/holdout IDs、HTML fingerprint 和 split 去重；
- exact model/reasoning、prompt/guide version 和 prompt SHA；
- 每 turn 的 phase、elapsed、events、tool counts、tokens、protocol retry 和 `write_restart_count`；
- authored files/hash、compile/contract、router、codec parse/text fixed point/governance；
- literal/hole/form/sample 数；
- visible/holdout assert、masked round-trip、drift、residual；
- exact mapped field TP/FP/FN、micro/macro-F1、record exact；
- extra/unmapped value、overcapture candidate 和 cross-field duplicate 指标；
- staging gate、benchmark quality gate 和 baseline delta。

必须区分三种“0”：

- `not_evaluated` 时的 visible `0/5` 只是没有 package 可执行，不是准确率 0%；
- `model_invoked=false` 可能表示异常边界未保留 telemetry，需结合 JSONL/error/envelope/files 判断；
- 0 drift 只表示模板结构断言未失败，不代表没有过量字段或 unexplained residual。

## 9. Terra r1-r10 真实迭代

固定数据集：SWDE `camera/beachaudio`，visible `0070,0216,0010,0187,0055`，holdout `0200,0238`。
所有 run 使用真实生产入口、`gpt-5.6-terra/high`、同一 900 秒 turn timeout；没有第二个 LLM judge。

| run | prompt / guide | total wall | turns / tools / total tokens | 结果与精确分类 |
| --- | --- | ---: | ---: | --- |
| r1 | v5 / guide v3 | 210.11s | 2 / 36 / 835,435 | 到达 staging；7/7 assert+RT、0 drift，但字段边界弱，visible/holdout micro-F1 `0.564/0.533` |
| r2 | v5 / guide v4 | 19.81s | 1 / 0 / 6,583 | select 在 0 evidence tool 时错误 `no_write`；workflow false refusal，未评模板 |
| r3 | v5 / guide v4 | 174.22s | 2 / 27 / 641,076 | 到达 staging，结构 7/7；visible exact gold gate 失败，micro-F1 `0.588`，因此 report failed |
| r4 | v8 / guide v5 | 499.89s | 13 tools / 1,763,219 tokens | N-way/output_path 已运行；finish 把 `supersedes["0.py"]` 写成文件名字符串，完整契约拒绝 |
| r5 | v8 / guide v6 | 241.26s | telemetry 未完整保留 | write 返回非法 `no_write`；empty-draft retry 尚未实现，未评模板 |
| r6 | v8 / guide v6 | 844.40s | 3 / 66 / 1,638,738 | 首个 BeachAudio 全硬门成功；1 次 validation repair，repair 读取 11 个 full artifacts，成本很高 |
| r7 | v8 / guide v6 | 88.91s | failed turn 0 tools / 6,992 tokens | 0-tool select 非法 envelope，把 `required_tools/apex_domain_id` 错放到 switch payload；Pydantic 拒绝 |
| r8 | v8 / guide v6 | 234.21s | 3 / 33 / 718,357 | write 155.89s 完成 authoring；repair 0-tool envelope 把 folder path 字符串放进 folder payload，契约拒绝 |
| r9 | v8 / guide v6 | 729.20s | 5 / 43 / 1,737,566 | select 首次零证据 `no_write`，retry 成功；write induction 2 次；repair 修一处但留下 generic `region_6`，最终 semantic validation 失败 |
| r10 | v8 / guide v7 | 430.13s | 2 / 36 / 1,032,413 | 完整成功；1 次 induction、0 repair、0 retry，visible/holdout 所有硬门和 exact field gate 通过 |

### 9.1 r1/r3 为什么“结构准确但字段不准确”

r1/r3 的 7 页均 assert ok、round-trip true、0 drift；错误不在 DOM 匹配，而在 coarse/generic hole 抽取的
字段边界。

| run | visible TP/FP/FN | visible micro/macro-F1 | holdout TP/FP/FN | holdout micro/macro-F1 | literal / holes |
| --- | --- | --- | --- | --- | --- |
| r1 | 11/4/13 | 0.564/0.616 | 4/2/5 | 0.533/0.600 | 31,518 / 50 var |
| r3 | 10/0/14 | 0.588/0.571 | 4/0/5 | 0.615/0.600 | 31,518 / 50 var |

r3 通过 exact-only mapping 去掉了 FP，但仍有大量 FN。由此得到的改进方向是拆解 rich/coarse boundary、恢复
stable markup 并语义命名 leaves，而不是放松 literal 或把字段差异做成 arm。

## 10. r6 成功 baseline 与 r10 最终结果

### 10.1 r6 baseline

报告：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v6-r6.json`。

- production wall `843.39s`，3 turns，66 tools；
- total tokens `1,638,738`，uncached input `154,125`，output `18,885`；
- induction 1 次，validation revisions 1；
- visible：5/5 assert、5/5 RT、0 drift、TP/FP/FN=`24/0/0`；
- holdout：2/2 assert、2/2 RT、0 drift、TP/FP/FN=`9/0/0`；
- visible/holdout micro+macro-F1、record exact 全为 1.0；
- literal `36,699`，holes `166`，forms `0`；
- staging gate 和 benchmark quality gate 均通过。

主要问题不是质量，而是 repair 成本：第三 turn 用 `417.20s`、33 tools、读取 11 个 full artifact；这直接推动
repair-only MCP、compact/focused profile 和 frozen repair handoff。

### 10.2 r10

报告：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r10.json`。

| 指标 | r10 |
| --- | ---: |
| production wall / agent elapsed | 429.16s / 428.972s |
| select / write | 65.61s / 363.37s |
| turns / tools | 2 / 36 |
| total / uncached input / output tokens | 1,032,413 / 75,883 / 13,938 |
| induction / validation revisions / retries | 1 / 0 / 0 |
| visible assert / RT / drift | 5/5 / 5/5 / 0 |
| holdout assert / RT / drift | 2/2 / 2/2 / 0 |
| visible TP/FP/FN, micro/macro-F1 | 24/0/0, 1.0/1.0 |
| holdout TP/FP/FN, micro/macro-F1 | 9/0/0, 1.0/1.0 |
| codec | 46,500 chars；literal 36,400；163 holes |
| hole kinds / forms | 158 var + 5 opt / 0 |
| semantic review targets | empty |

r10 与 r6 使用同一代码评测口径和固定 split。质量完全保持，agent elapsed 减少 `413.81s`，tools 减少 30，
total tokens 减少 606,325，uncached input 减少 78,242，output 减少 4,947，validation revision 从 1 降为
0。不能把这个差值全归因于 prompt；provider 方差和模型行为也在 wall/token 中，但工具面和 repair 消失是可审计
的结构性变化。

### 10.3 exact F1 之外的质量信号

r10 对 SWDE 三个 gold attributes 的 exact mapped quality 是 100%，但仍抽取大量 gold 未定义值：

| 指标 | visible | holdout |
| --- | ---: | ---: |
| extra/gold-unmapped value rate | 0.9682 | 0.9683 |
| overcapture candidates | 86 | 86 |
| cross-field duplicate value rate | 0.2274 | 0.2444 |
| cross-field duplicate page rate | 1.0 | 1.0 |

这不应被误写成 exact field FP：gold mapping 的 TP/FP/FN 确实为 `24/0/0` 和 `9/0/0`。它说明当前 codec
更像“最大可逆页面记录”而不是“最小业务 schema”。后续可通过确定性 alias/derive、relation evidence、
明确的 `extract=false` 或业务 projection 减少冗余，但不得删除最大模板需要的变量，也不得用 LLM judge 决定。

## 11. r11-r19 逆序真实链路

报告：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r11-reversed.json`。

r11 只把 visible IDs 逆序为 `0055,0187,0010,0216,0070`，模型、prompt、guide、代码和 holdout 均与 r10
相同。结果：

- select 成功；
- write `123.27s`，8 个工具，但只有 `describe_tool/list_tools/read_generation_guide`；
- 0 induction、0 file change、draft 为空；
- 最终输出 `request_switch` 形状但缺 `switch_target.choice`，完整 envelope validation 拒绝；
- report total wall `164.89s`，2 turns、16 total tools、249,522 tokens；
- deterministic evaluation 为 `not_evaluated:generation_did_not_reach_staging`。

因此 r11 是 workflow/protocol failure，不是 order-quality failure；不能把报告中的 visible `0/5` 当作逆序后准确率
0，也不能比较 codec SHA。

后续 fresh runs：

| run | model/proxy | wall / tools / tokens | 到达位置与分类 |
| --- | --- | ---: | --- |
| r12 | Terra / no proxy | 42.60s / 1 / 27,742 | 两个 select turns；只有一次 `command_execution`，0 MCP evidence，最终零证据 `no_write`；MCP-session availability failure |
| r13 | Terra / no proxy | 108.81s / 2 / 96,323 | 两个 select turns；两次均只有 `command_execution`，0 MCP，零证据 `no_write`；第二次连续 Terra no-MCP failure |
| r14 | Sol / no proxy | 87.14s / 10 / 127,308 | 显式 fresh model fallback；select 用 8 个 MCP tools 成功，write 未 induction，输出空 `request_switch`，缺 `switch_target.choice` |
| r15 | Sol / no proxy | 42.53s / 0 / 14,200 | 两个 select turns 均 0 tool/0 MCP，零证据 `no_write`；未测试 write protocol retry |
| r16 | Sol / `127.0.0.1:20171` | 286.26s / 24 / 467,772 | select MCP 成功；write 1 次 induction 并落盘 39,542-byte codec，本地 edit transport 失效后误用空 `request_switch`；未到 staging |

r12/r13 之后从 Terra fresh 切到 Sol，严格符合有序 fallback；没有 run 内换模。r14 证明 Sol/select MCP 可用，
r15 又出现 no-MCP，r16 配置代理后 select/write MCP 和 induction 都成功，因此这些 run 主要测到 provider/MCP/
authoring transport 稳定性，不是模板顺序质量。r16 已有 authoring progress，程序拒绝把它当成 untouched-draft
protocol retry；新增的显式一次性 `request_restart` 正是为该边界提供同 lease continuation。

### 11.1 r17：到达 staging；runtime 回归已关闭，holdout drift 保留

r17 使用相同逆序 visible IDs、显式 `gpt-5.6-sol/high` 和 `127.0.0.1:20171` 代理，完整 report 为
`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r17-reversed-restart.json`。它首次把逆序真实 LLM
链路推进到 review staging：

| 指标 | r17 |
| --- | ---: |
| total wall / agent elapsed | 710.13s / 708.855s |
| turns / tools | 2 / 64 |
| total / uncached input / output tokens | 3,597,598 / 185,356 / 26,386 |
| induction / file changes | 1 / 9 |
| restart / protocol retry / repair / validation revision | 0 / 0 / 0 / 0 |
| visible assert / RT / drift | 5/5 / 5/5 / 0 |
| holdout assert / RT / drift | 1/2 / 2/2 / 1 |
| visible TP/FP/FN, micro-F1 | 24/0/0, 1.0 |
| holdout TP/FP/FN, micro-F1 | 9/0/0, 1.0 |
| codec | 46,197 chars；literal 36,968；168 holes |
| hole kinds / forms | 160 var + 8 opt / 0 |

select prompt 为 1,130 chars，耗时 93.36s、8 tools、51,126 tokens；write prompt 为 2,672 chars，耗时
615.50s、56 tools、3,546,472 tokens。两阶段都先因本机 `disable_response_storage` 不被当前 CLI 接受而产生一次
0-event strict-config 失败，再按既定 same-model 规则去掉该字段成功；没有 fresh model/session fallback。write 的
56 tools 中包含 12 次总计中的 8 次 `describe_tool`、11 次 `validate_codec` 和唯一一次 induction，是后续压缩
discovery/重复验证成本的主要证据。

原始 r17 中 `0200` 为 ok；`0238` 在 residual 应用前报
`ValueError: invalid residual op at index 22: span exceeds rendered length`。根因是 codec 在同一 top-level scope
三次引用 stored field `a_title_5`：两个 title attribute 的 observed 值各 183 chars，链接文本为 174 chars。
旧 extractor 按 `183 + 183 + 174` 推进坐标，record/render 最终却只能在三处复用一个 174-char 值，因此 rendered
长度相差 18 chars，末端 residual op 越界且中段坐标已经漂移。

修复没有改变 codec 或把差异改成 arm：scope 内统一 render 值只确定一次，后续不同 observed 值写入局部 residual，
并明确报告 `equal/repeated_field_values_differ`。保留原报告后，使用同一生成产物做 deterministic 重评，另存为
`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r17-reversed-restart-runtime-fixed.json`。结果是
0238 `error/RT=false -> drift(1)/RT=true`，holdout RT `1/2 -> 2/2`；assert ok 仍为 1/2，visible 5/5、codec
SHA、字段记录和全部 field metrics 均不变。该重评只耗时 0.25s，没有再次调用 LLM，因此没有引入新模型方差。

`expansion_ready=false` 仍是正确结论：生产 staging gate 只把 visible 作为 hard gate，holdout 明确是 diagnostic
repair signal。顶层 `status=ok` 表示真实生成与 staging 成功，不表示 holdout 无 drift。

r17 最终 governed codec SHA 为 `4420a5fa...9994fee2`，与 r10 的 `9c5e307e...d3cc096e` 不同；bytes、literal、
holes 也分别为 `46,197/36,968/168` 对 `46,500/36,400/163`。因此本次不能宣称真实 LLM artifact exact order
equivalent；虽然 mapped field F1 和 byte round-trip 相同，0238 的显式结构 drift 仍使 semantic acceptance
尚未等价。确定性真实 SWDE 顺序 benchmark 的 36/36 hard gates 仍证明 induction 算法本身对已测顺序 exact
invariant，但不能替代 LLM 对
codec 的后续 authoring 行为。

r17 的冗余信号优于 r10：visible/holdout overcapture candidates 都由 86 降到 62，cross-field duplicate value
rate 由 `22.74%/24.44%` 降到 `6.07%/8.53%`；但 gold-unmapped value rate 仍为
`96.11%/96.12%`。这说明较少重复字段是正向变化，却不能抵消 0238 structural drift，也不能单独证明模板
更好。

此外 `write_restart_count=0`：r17 的首个 write turn 直接完成，没有遇到需要 restart 的 transport failure。
它验证了新 wire 没有破坏正常路径，却没有真实触发或验证 same-draft restart lineage；这一能力目前只有确定性测试
证据，不能把 run 名称里的 `restart` 当成实际发生过 restart。

### 11.2 r18：select evidence failure，未测试到 Guide v8

r18 report 为
`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v8-r18-reversed-field-uniqueness.json`。它按计划固定
`gpt-5.6-sol/high`、`127.0.0.1:20171`、同一逆序 visible 和 `0200,0238` holdout，但在 select 结束：

| 指标 | r18 |
| --- | ---: |
| total / agent elapsed | 93.64s / 92.966s |
| select / write turns | 2 / 0 |
| evidence retry / protocol retry | 1 / 0 |
| tools | 1；仅 `list_tools` |
| total / uncached input / output tokens | 67,817 / 17,579 / 28,350 |
| authored files / induction / staging | 0 / 0 / 0 |

第一次 select 用 1,130-char prompt，82.08s，只调用 `list_tools`；第二次 evidence retry 用 1,558-char prompt，
10.88s，0 tool。两次都返回 `no_write`，但没有完成任何 stored-evidence tool，supervisor 最终以
`select returned no_write without completing any stored-evidence tool` fail closed。两 turn 均保持 Sol/high；各自的
首个 strict-config attempt 仍因 `disable_response_storage` 0-event 失败，去掉该本机字段后的 same-model attempt
才返回。

因此 r18 是 provider/MCP/tool-use availability failure，不是 stored-address hard gate 或模板质量失败。它没有进入
write、没有读取 authoring guide、没有产生 draft，也没有 deterministic evaluation；visible/holdout 的 0 值或缺失
值都不得解释为准确率。Guide v8 的真实 repair 行为仍未被 provider run 覆盖。

### 11.3 r19：direct evidence 与 stored-address gate 完整成功

r18 说明 select 的 `list_tools -> describe_tool -> call_tool` 渐进发现链仍可能在第一步后停住。当前已实现一个
无参数、只读、select-only 的 direct MCP `inspect_select_evidence`：一次返回 apex counts 和最多 10 条 bounded
capture summaries，让模型先拿到足以决定 `request_folder/no_write` 的最小证据；URL/content-type/message 分别限制
为 300/100/300 chars，不返回 HTML 或 artifact content。现有 meta tools 继续保留，用于确有必要的深入查询，不
扩大 write/induction/bulk-HTML 权限。工具复用 apex-bound low-priv executor，且定义暴露与 dispatch 都检查 phase；
write/repair 均不可见也不可调用。

协议审查发现并已关闭两个 P0，证明不能只加 prompt/tool 后直接跑真实测试：

- evidence gate 现在通过 `validate_select` 在每次 select envelope 后、任何 `no_write` 或
  `request_folder`/grant 之前执行；零证据任一 action 都只允许一次 bounded fresh retry；
- telemetry 以 `tool_error_name_counts` 区分 called/error，只有 `count - errors > 0` 才算成功 evidence；MCP
  transport 对非 ok 响应设置 `isError=true`，adapter 只保存状态/计数，不把 evidence payload 复制进 audit。

该变化已把 prompt profile 升为 v9；static select 为 1004 chars、SHA-256
`b0ab1a11539c62536d15836bc66aa189ac4771ee16cd4f53cb0a99d26a4fe8e1`，比 v8 增加 94 chars；write prompt
完全不变。实现聚焦 143/143 和 `git diff --check` 已通过。没有选择 host-preloaded evidence，因为它会把本可按需
获取的证据变成每 turn 常驻上下文并模糊 tool audit；也没有只改 prompt，因为 r18 已证明“知道原则”不保证完成
工具链。

r19 report 为
`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v8-r19-reversed-direct-evidence.json`。它固定
Sol/high、20171 proxy 和同一逆序 split，完整结果为：

| 指标 | r19 |
| --- | ---: |
| total wall / agent elapsed | 1077.57s / 1076.363s |
| select / write elapsed | 201.91s / 874.45s |
| turns / tools / tool errors | 2 / 39 / 3（均为 `command_execution`） |
| total / uncached input / output tokens | 1,288,171 / 187,629 / 12,542 |
| direct evidence calls / errors / evidence retries | 1 / 0 / 0 |
| induction / validation revisions / other retries / restart | 1 / 0 / 0 / 0 |
| visible assert / RT / drift | 5/5 / 5/5 / 0 |
| holdout assert / RT / drift | 2/2 / 2/2 / 0 |
| visible TP/FP/FN, micro-F1 | 24/0/0, 1.0 |
| holdout TP/FP/FN, micro-F1 | 9/0/0, 1.0 |
| codec | 46,736 chars；literal 36,514；166 holes |
| hole kinds / forms | 161 var + 5 opt / 0 |
| duplicate stored addresses / expansion ready | 0 / true |

select 的 actual prompt 为 1,267 chars，直接调用 `inspect_select_evidence` 一次后返回 `request_folder:new`；
bootstrap 是成功 evidence，故没有 evidence retry。write actual prompt 为 2,680 chars；同一 run 的两 turn 都显式
固定 Sol/high，各自只发生一次 `disable_response_storage` 的 0-event local-config compatibility attempt，没有 fresh
model/session fallback。

最终 draft validation 的 `duplicate_stored_addresses`、counts 和 targets 均为空，历史 visible 5 页全过；初稿在
Guide v8 下已经 clean，因此 `validation_revisions=0`。这证明 prompt+gate 没破坏成功路径，但真实 provider run
没有触发 collision repair；拒绝/全量-target repair 证据仍来自 r17 codec 的 27-address 重放和确定性测试。

相对 r17，r19 tools 减少 25，total tokens 减少 2,309,427（64.2%），output tokens 减少 13,844，holdout
assert 由 1/2 提升为 2/2；但 agent elapsed 增加 367.51s，说明 token/tool 更少不保证 provider wall 更短。
uncached input 仅增加 2,273，主要总 token 收益来自 cache/repeated-context 行为而不是删掉任务语义。

r19 governed codec SHA 为 `a7686238...824311b`，不同于 r10 和 r17，所以仍不能把真实 LLM run 写成 exact order
invariance；它在固定 7 页上的 assert/RT/drift/field 语义质量与 r10 相同。地址唯一也不等于字段投影最小：r19
visible/holdout overcapture 都为 89，cross-field duplicate value rate 为 `23.57%/25.23%`，比 r17 的
`62` 和 `6.07%/8.53%` 更高，也略高于 r10。下一步应改善 equality derive/业务 projection，而不能放松最大模板
或重新允许多个 active writes 共用一个 stored address。

### 11.4 r20：首次真实 restart，但未到 induction

r20 report 为 `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v9-r20-auto-identity.json`。它固定
Sol/high、20171 和同一 split，select direct evidence 成功，但 write MCP surface 两次都不可用：

| 指标 | r20 |
| --- | ---: |
| total / agent elapsed | 68.31s / 67.654s |
| select / write turns | 1 / 2 |
| tools | 1；仅 `inspect_select_evidence` |
| total / uncached input / output tokens | 96,538 / 53,057 / 14,681 |
| evidence retry / write restart | 0 / 1 |
| authored files / induction / staging | 0 / 0 / 0 |

select 在 18.997s 内完成 direct evidence 并正确 grant。首个 write 为 0 tool，18.586s 后显式返回合法
`request_restart payload={}`；程序确认 grant baseline 未变，保持同 lease/folder/Sol-high，把 session 清空并只允许
一次 fresh continuation。restart prompt 为 1044 chars，但第二个 write 仍 0 tool，30.071s 后返回一个缺少
`artifacts.scripts/codecs/router` 的非法 finish，完整 envelope validation fail closed。

这是 `request_restart` 第一次在真实 provider run 中被实际触发，证明 same-lease/model 一次性控制流可走通；但
draft 为空、没有 codec，因此没有覆盖 r16 所需的“保留 partial codec、禁止 re-induction、继续补文件”能力。
r20 也没有读取 Guide v9、调用 induction 或触发 exact-equality gate，必须分类为 provider/MCP availability +
protocol failure，不能评价 auto identity/template quality。

## 12. 截至 r20 的 deterministic SWDE + Dragnet 结果（历史）

两个当前报告都固定 production induction k=5、四个 SWDE sites，并保持 `uses_real_llm=false`：

- medium：`.artifacts/codec-benchmark/report-current-k5-dev2-test3.json`，每站 induction/dev/test=`5/2/3`，
  Dragnet 4 cases；
- full：`.artifacts/codec-benchmark/report-current-k5-dev8-test12-dragnet8.json`，每站最多 25 页、
  induction/dev/test=`5/8/12`，Dragnet 8 cases。

### 12.1 SWDE

| 指标 | medium | full |
| --- | ---: | ---: |
| heldout pages | 12 | 48 |
| status | 5 ok / 7 drift | 14 ok / 28 drift / 6 route mismatch |
| natural ok rate | 41.67% | 29.17% |
| repair signal rate | 58.33% | 70.83% |
| legacy eligible RT | 5/5 | 14/14 |
| extractable TP/FP/FN | 31/4/16 | 97/2/92 |
| extractable micro-F1 mean / pooled | 0.626 / 0.756 | 0.567 / 0.674 |
| strict business-field TP/FP/FN | 9/2/38 | 18/1/171 |
| strict business-field micro-F1 mean / pooled | 0.180 / 0.310 | 0.120 / 0.173 |
| mean literal bytes / holes | 38,874 / 111.5 | 38,874 / 111.5 |

更多 heldout 页降低 natural acceptance 和 field F1，说明当前最大模板的未见结构覆盖、coarse boundary 和业务
projection 仍不足；这些页是 drift/repair 输入，不应通过提前放松稳定 literal 来提高一次性 pass rate。

medium residual breakdown 的四站 test 合计 declared bytes `0`、unexplained bytes `83,436`，12/12 页面有
unexplained residual；该报告尚无 all-status RT，不能推断 7 个 drift 页是否可逆。full breakdown 与 drift
round-trip 修复后的完整口径见 §7.1。

### 12.2 Dragnet

| 指标 | medium（4 cases/8 pages） | full（8 cases/16 pages） |
| --- | ---: | ---: |
| evidence content recall | 1.0 | 1.0 |
| evidence noise leakage | 0 | 0 |
| evidence volatile F1 | 1.0 | 1.0 |
| evidence round-trip | 8/8 | 16/16 |
| identity content recall | 1.0 | 1.0 |
| identity noise leakage | 21.05% | 20.87% |
| aggressive content recall | 0 | 0 |

evidence 策略达到完整正文、零噪声和完整 volatile/round-trip；identity 与 aggressive 是有效负对照，分别暴露
噪声泄漏和正文丢失，不能只报告 evidence 的成功结果。

### 12.3 Mixed three-form selection

固定 mixed capability corpus 归纳 3 个 forms，训练 9/9 路由成功；heldout 12 页只有 2 页成功路由，form
accuracy `16.67%`、form coverage `33.33%`，wrong-route 和 ambiguity 均为 0。structure-only track 为
0/12；这说明当前问题是覆盖不足而非错路由，且真实 dataset expansion 仍需更多重复 DOM form 证据。

## 13. 截至 r20 的待改进项（历史）

1. **P0 drift round-trip（已完成）**：full all-status drift 已由 `0/28` 修复为 `28/28`，同时保持四站 codec
   SHA、status、drift item/reason、历史 ok 页和字段指标逐项不变；route mismatch `0/6` 仍作为独立非目标状态。
2. **真实 fresh-run 重复性**：r19 以逆序输入、1 次 induction 到达 staging，7/7 assert + RT、0 drift、
   duplicate stored addresses=0；但 final codec 仍不与 r10 exact 相等，所以真实 LLM exact order equivalence 未被
   证明。auto identity collapse 在 r19 后接入；r20 未到 induction，当前代码仍需 r21 真实重跑。r20 虽首次
   触发 restart，但 draft 为空，真实 partial-codec restart lineage 仍未覆盖。
3. **字段冗余/重复**：r19 exact mapped F1 为 1.0，地址也唯一，但 overcapture=89、holdout cross-field
   duplicate value rate=25.23%。deterministic collapse 已在内存把 stored 166->134，并按要求让 0238 drift+RT；
   但完整 field metrics 未持久化。r20 必须量化 equality derive 收益，再继续做业务 projection，不能恢复地址碰撞。
4. **Unexplained residual**：full 48/48 页有 unexplained residual；应区分 declared/source spelling、
   canonicalization 和真正未结构化区域，且不得让 residual 吞掉 drift。
5. **小站 induction 固定开销**：四站总 speedup 为 3.67x，但 BeachAudio/Newegg/ESPN 的 k=5/10 均慢于
   legacy；identity collapse 又给同-seed BeachAudio k=5 增加 19.2%。优化应集中在
   certification/cache/candidate reuse，不得删 exact fallback、二次 assert 或历史 hard gates。
6. **真实多 form 证据**：r10 为 0 form；oneof/不同 arm 字段/separator iterator 已有合成和确定性回归，但仍需
   扩大 SWDE vertical/Dragnet 获得真实重复 DOM 多形态样本。
7. **协议/MCP/transport 偶发**：r7/r8/r11/r14/r16 有错误 action payload，r12/r13/r15 无 MCP；r18 只做
   `list_tools` 后两次无证据 `no_write`。initial-write protocol retry 只有 draft 与 grant baseline 完全一致、
   无 authoring tool 且仅有一个 write turn 时才启用；partial authoring 只能显式 request_restart。Prompt v9 已
   增加 bounded direct evidence bootstrap 和 action-independent evidence gate；r19/r20 都以 1 次成功 direct
   call、0 retry 完成 select，关闭了该具体失败。r20 又暴露 write MCP 可用性仍独立偶发，restart 不能替代工具
   surface；所有重试都不能扩大为通用无限重试或绕过 phase scope。
8. **Prompt/tool 成本**：r19 相对 r17 把 tools 从 64 降到 39、tokens 从 3.60M 降到 1.29M，但 wall 反而从
   708.85s 增到 1076.36s。下一步先做多个完成 run 的方差基线，再判断是否减少 9 次 `describe_tool` 或其他
   discovery；不能只按一次 wall 或 token 改 prompt。
9. **扩大数据集**：先用 Prompt v9 + Guide v9 完成 r21 最新代码闭环，再保持同一代码扩大 SWDE + Dragnet，
   最后做 Wiki 真实 Codex fresh run；任一新 case 必须同时报告结构、round-trip、字段、residual、
   literal/hole/form、tool/token 和 latency。

## 14. r1--r20 证据索引与验证状态（历史）

主要报告：

- r6：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v6-r6.json`；
- r10：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r10.json`；
- r11：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r11-reversed.json`；
- r12/r13：`.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r12-reversed-retry-pinned.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-terra-v8-guide-v7-r13-reversed-final.json`；
- r14--r16：`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r14-reversed.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r15-reversed-retry.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r16-reversed-proxy.json`；
- r17：`.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r17-reversed-restart.json`；
- r17 runtime fixed 重评：
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v7-r17-reversed-restart-runtime-fixed.json`；
- r18 preflight/failure：
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v8-r18-preflight.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v8-guide-v8-r18-reversed-field-uniqueness.json`；
- r19 preflight/success：
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v8-r19-preflight.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v8-r19-reversed-direct-evidence.json`；
- r20 preflight/failure：
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v9-r20-preflight.json`、
  `.artifacts/site-ai-codex-eval/swde-beachaudio-sol-v9-guide-v9-r20-auto-identity.json`；
- N-way/页数趋势：`.artifacts/codec-benchmark/induction-beachaudio-nway-final-v2.json`；
- 真实 SWDE 顺序不变：`.artifacts/codec-benchmark/order-invariance-swde-4sites-k2-k5-k10.json`；
- identity collapse 后顺序不变：
  `.artifacts/codec-benchmark/order-invariance-swde-4sites-k2-k5-k10-identity-collapse.json`；
- 当前 paired scaling：`.artifacts/codec-benchmark/report-induction-current-k2-k5-k10.json`；
- 当前 medium/full dataset：`.artifacts/codec-benchmark/report-current-k5-dev2-test3.json`、
  `.artifacts/codec-benchmark/report-current-k5-dev8-test12-dragnet8.json`；
- drift all-status round-trip fixed：
  `.artifacts/codec-benchmark/report-current-k5-dev8-test12-dragnet8-drift-rt-fixed.json`；
- 完整 deterministic dataset、repair、browser 与 scaling 历史：`docs/codec-dataset-benchmark.md`。

当前代码检查点已有：

- request_restart 相关 Codex transport、generation、lease/restart、prompts 和 benchmark 五个文件共 124/124
  通过；命令固定禁用 bytecode/cache，并以 `--confcutdir=tests/unit` 隔离共享 worktree 的无关 conftest；
- Guide v8/stored-address 最终聚焦 120/120 通过，codec/governance 扩展 285/285 通过；
- Prompt v9/direct evidence bootstrap 自身聚焦 143/143 通过；最终 prompts/MCP/Codex/generation/lease/
  benchmark 六文件聚焦 149/149 通过；
- exact-equality collapse 聚焦 7/7、最终 template-tree/codec governance/site-package/tool/benchmark
  488/488 通过；
- Guide v9/remaining exact-equality finish gate 聚焦 232/232 通过；
- 最新 `tests/unit` 为 2011 collected、2009 selected/passed、2 deselected，exit 0；
- Site-AI 聚焦套件最近 471 项通过；
- template-tree/browser/round-trip 聚焦 450+ 项通过；
- `git diff --check` 通过。

Prompt v9、Guide v9/exact-equality gate 相关 `compileall` 与 relevant `git diff --check` 也均 exit 0。

drift residual 修复后，template-tree/residual/extract/round-trip 相关 314 项通过，且相关文件
`git diff --check` 通过；共享工作树的普通 pytest 当时受无关的 `configure_process_local_apex_throttle` 导入缺失
阻断，因此该轮用 `--confcutdir=tests/unit` 隔离验证。

重复 stored-field residual 坐标修复及 r17 重评后，以下套件 370/370 通过：

```bash
rtk proxy pytest -q tests/unit/test_template_tree_*.py \
  tests/unit/test_codec_roundtrip_invariance.py \
  tests/unit/test_codec_browser_roundtrip_invariance.py \
  tests/unit/test_site_ai_codec_extraction.py
```

相关 `extract.py`/residual test 的 `git diff --check` 通过；四站固定 k5/dev8/test12 真实回归的 status counts 不变，
drift RT 仍分别为 BeachAudio 5/5、Newegg 3/3、ESPN 8/8、Wiki 12/12。最新共享 worktree 的 full unit、聚焦、
compileall 和 diff-check 已完成；r20 已在空 draft 中真实触发 `request_restart`，但没有覆盖 partial-codec lineage。
报告必须保存失败/修复前 run，不能只保留成功样本，也不能把 provider/workflow failure 混入模板准确率统计。

## 15. 当前 Prompt v29 / Guide v25 与代码流程

本节取代 §3.2--§4 中带“当前”措辞的旧 v9/v25 描述；旧节仍用于解释 r1--r24。冻结源码为
`src/webarchiver/site_ai/agent_prompts.py` 与 `src/webarchiver/site_ai/generation_guide.py`。

| 内容 | chars | SHA-256 |
| --- | ---: | --- |
| static select | 1163 | `2996e4922b7f63b3c0f06350994286ca9ea2ae95058b95f028162cb7d2c66c66` |
| static write | 1388 | `a4563846d6afe9deed5eea34e573c779989d4ed21a61493a59fe9d02926b66be` |
| static 合计 | 2551 | select/write 分阶段发送，不在同一 turn 重复 |
| Guide v25 content | 按 topic 披露 | `16641380157e6a294721bd3458cce6a790d8da168a7f3da8f03a964026e00a54` |

### 15.1 最小常驻意图与渐进式披露

v25 建立的常驻文本原则仍保留：只放不能交给工具输出临时解释的约束。stored evidence 是输入、运行时代码确定性且
不得调用 LLM、
最大化观测页 shared literal、字段/文本/属性值差异只能是 var、singleton 不是 arm、只有重复且不兼容的 DOM
结构允许 oneof、future drift 以后修。select 只消费 supervisor 已附的 bounded evidence；没有 handoff 时才调用一次
`inspect_select_evidence`。write 不再常驻完整 bootstrap manifest，而是接收 trusted AUTHOR CONTRACT 加
deterministic AUTHOR BRIEF；模型不得 re-induce/profile/scan/fetch/shell，只处理 brief 中命名的
markup/semantic/equality targets，并用一个 patch 完成标准 crawler/router fast path。

语法、crawler scaffold、route 细节、codec/profile/relation/finish 规则仍放在 Guide topic；v23 的 write topic 将
author scaffold、router contract 和“AUTHOR 无 MCP”规则合并为一次可信合同。supervisor bootstrap 会把最多两个
generic rich semantic targets、markup-centered samples 与 exact codec spans 直接附给 author，避免模型先 profile
全局再决定看哪里。
这不是减少 hard gate：最终 fixed point、governance、stored-address uniqueness、semantic review、exact equality、
visible assert 与 byte-exact round-trip 全由程序重新计算。

v27 把 maximality 的对象收紧为 actual DOM：script/style/raw-text 或 embedded data 中的 tag-like text 始终保留为
var，不得因为字符串里出现 `<span>`/`<img>` 就生成 `lift_shared_markup`。Guide v24 同时要求按
`common_shape` 的有序 tag 序列恢复同位置共享结构；`common_tags` 只能说明集合相交，不能证明相邻、嵌套或顺序。
post-r58 deterministic profiler 也把 attribute value 与 comment value 标成 non-DOM origin；`common_shape` 报告保留
`total/truncated`，截断展示不能伪装成完整结构。
v28 不再让 author/repair handoff 暗示可调用 webarchiver MCP：这两个 phase 的 surface 为 0，模型只消费已经披露的
brief/target 和 draft；select/write 的证据工具仍按 phase 渐进披露。

### 15.2 统一 structured repair targets

draft validation 不再让某个 codec 的 text fixed-point failure 全局阻断 historical validation；同轮继续聚合每个 codec
的历史 assert/round-trip、shared-markup、semantic、equality、address 和 router 证据。统一 target 现在有七类：

- `historical_drift`：`codec/field/drift_kind/reason/expected/observed/samples`，sample 带 index、capture ID、URL；
- `historical_sample_failure`：assert 已到 `ok` 但 masked round-trip 或其他逐样本 hard check 未通过；
- `lift_shared_markup`：只给 named field、common tags、shape/profile counts 和 bounded focused evidence；
- `identity_derive`：精确 `source -> field`；
- `resolve_generic_field`：精确 generic field 及相邻 literal/values/markup evidence；
- `unique_record_addresses`：完整 bounded address page、offset 和总数；超过 page limit 时通过后续 validation page 继续；
- `router_contract`：`file/required_export/allowed_scripts/sample_urls/expected_routes/replace_entire_file=true`，要求
  整体替换无效 router，禁止在坏文件后追加 alias。

repair prompt 只序列化当前 deterministic target page，不再复制整份 validation report 或旧 session 历史。每页最多
128 targets，报告同时带 `limit/returned/total/omitted/has_more/page_complete/evidence_truncated`；模型完成一页后，
程序重新验证并在仍有 target 时提供下一页。每次 repair 都是 fresh Codex session，MCP 工具面为空；允许的动作仅为
文件 patch 和 unchanged artifact declaration 的 `finish`，之后由
supervisor 做全量验证。每次失败还会持久化 `validation-attempt-N.json`，因此失败证据可审计且不会因下一次 provider
turn 覆盖而丢失。

historical drift 的 reporting 层会为缺少 `observed` 的 anchor 尝试精确、局部的一字符引号/反斜杠变体；它只用于
生成 repair evidence，不进入 `assert_extract` 热路径，也不根据 partial extraction 推断新的 semantic/equality。
长值不会伪装成完整文本：160-char bounded excerpt 附带 representation、原始 chars/UTF-8 bytes、SHA-256 和
`truncated=true`；字符串差异附带 first-difference 与前后 48-char span。原 fail-fast round-trip API、status 与错误
文案保持不变；新增 observation API 才逐样本返回完整结构化结果。

v27 进一步把 codec span 改为 escape-aware marker/literal 解析并保留 raw source offset，qualified marker 只在其真实
父范围内定位；historical field path 的尾部 `.` 先 canonicalize。round-trip difference 与 author/validator 共享同一
mask-aware evidence，只从失败的 unmasked segment 给 bounded 上下文，避免把 masked/opaque 原文复制进 prompt。

### 15.3 Finish canonicalization、fresh repair 与 author-stall recovery

finish artifact declaration 先 canonicalize，再把成功或失败 validation report 注入 supervisor outcome；模型不能靠
改变声明绕过 lineage。validation repair 固定 fresh session，避免 resume r38 那种百万 token 上下文。若 production
author 在 deterministic bootstrap 后直接 `finish`，但 bootstrap codec 之外没有任何 draft 变化，程序只 fresh
重试一次完整 author prompt；第二次仍不改即报：

```text
author turn finished without changing the deterministic bootstrap draft after one fresh retry
```

该路径计入 `write_stall_retry_count`，不进入 validation revision。它把“模型没有用工具/没有写文件”和“模型写了
错误模板”分开：前者是 provider/tool-use availability，后者才产生可修复的 deterministic targets。

r58 证明 repair 也需要同等 progress gate：validation attempt 2 与 3 的 codec SHA 都是
`56fef5a4...a435c`，中间 turn 只完成两个 MCP resource-list item，没有 `file_change`，但旧流程仍继续验证并花掉一次
revision。当前流程在每个 repair 前建立 checkpoint，并无条件要求恰好一次成功 `file_change`、至少一个声明 artifact
确实变化、无其他 repair tool、无声明范围外修改；此前缺失但已声明的文件允许创建。相对路径先 canonicalize，
checkpoint 恢复后再次核对 source snapshot。无有效进展时丢弃该 turn 并允许一次同模型 fresh retry，不计
validation revision；再次 stall 则 fail closed，分别计入
`repair_stall_retry_count`/`repair_stall_failure_count`。

### 15.4 v25 基础成本与安全修正、后续闭环

v25 将完整 bootstrap manifest 与 LLM author brief 分离。r50 的 audit 记录 author prompt：
`prompt_bytes=11,576`、`base_prompt=1,281`、`guide=1,771`、`brief=8,422`、
`amplification_ratio=0.992285`、`repetition_ratio=0.001423`，低于 hard budgets `12,000/1.08/0.12`；
相较 r43 四个 prompt 合计 `31,603` chars，r50 四个 prompt 文件合计 `18,793` chars，约减少 40.5%。zero-target
scaffold-only brief 另有 `<4,500` bytes 回归门。完整 audit manifest 仍留在 run-dir，不进入 author context。

repair target 的精度缺口已修正为可审计分页：长值附 SHA、representation、原始长度、`truncated` 标志和
first-difference spans；超过 128 个 target 不再静默丢失，而是以 `has_more/total/omitted` 形成下一次 deterministic
page。新增 `router_contract` target 要求整体替换坏 router，并给出每个历史 URL 的 expected route。仍未证明的是
真实 LLM 是否会稳定遵循这些 target：r50 的三次 patch 仍生成了非法 router，r51 尚未执行到 repair。

preflight 现在启动真实项目 MCP stdio，逐 phase 执行 `initialize + tools/list`，并把 artifact root 放入临时目录，
避免 probe 污染 evaluation workspace。r49 的四阶段结果为 select 4 tools、write 9 tools、author 0、repair 0，
全部 `exact_surface=true`；因此后续 r50/r51 的失败可以排除“本地 MCP schema/side effect probe”这一类已知原因。
Luna -> Terra -> Sol 仍是独立 fresh evaluation，尚无自动外层 runner；这不影响单 run 内禁止换模的约束。

### 15.5 失败 run 指标归一化

r57/r58 这类失败报告的 agent telemetry 位于 `run.agent_error.transport_metrics`，而旧 comparison 只读取
`run.agent_generation.agent.*`；后者在失败时为 null，所以旧报告会把实际存在的 validation/repair 指标显示为
null，r58 甚至保留了与五个 `validation-attempt-N.json` 相矛盾的 `validation_revisions=0`。历史 JSON 不回写；
分析旧 run 时以 audit event 和 validation-attempt artifacts 为准。

当前 benchmark 已把失败 transport metrics 规范化为 `agent_generation.agent` 形状，并让 comparison 在旧格式上回退
读取 `agent_error.transport_metrics`。workflow summary 新增 `validation_revisions`、`validation_failure_count`、
`repair_stall_retry_count`、`repair_stall_failure_count`，同时汇总 `author_prompt` audit 和每个
`validation-attempt-N.json` 的 bytes/SHA、target count、artifact hash 与失败类型。该修复只改善后续报告完整性，
不改变旧 run 的模板质量结论，也没有调用第二个 LLM judge。

### 15.6 v29/v25 prompt budget 与 target-local gate

v29 保持 static select/write 的内容与 SHA 不变，只升级 profile 为 `site-ai-agent-progressive-v29`；Guide v25
的 content SHA 为
`16641380157e6a294721bd3458cce6a790d8da168a7f3da8f03a964026e00a54`。Guide v25 将 supplied `codec_span` 明确为
编辑边界，并要求 author 只替换现有 marker、保留 changing leaves 为 vars；这与“最大化已观测稳定 literal”一致，
不把偶然结构预先放松为 var。

author prompt 在发送给 Codex CLI 前由程序计算 UTF-8 bytes、16-token repetition ratio 和 source-to-prompt
amplification ratio。硬门是 `bytes <= 12,000`、`repetition_ratio <= 0.12`、`amplification_ratio <= 1.08`；
任一超限都会持久化 `author_prompt` audit（包含 prompt/brief SHA、target count 和 violations），随后直接
抛出 `AgentGenerationError`，不截断、不重写、不调用 author tool、不消耗 validation revision。r64 的
`13,004 > 12,000` 正是该 fail-closed 路径；其 repetition `0.006357` 与 amplification `0.993127` 本身均未超限。

repair 另有 target-local gate。每个带 `codec_span` 的 target 先绑定 checkpoint source SHA 和 marker/literal
raw range；codec 改动只能落在这些 range（block marker 会扩展到平衡 block），codec config 只能改动引用该 target
field 的结构。`router_contract` 明确是 whole-file target；声明范围外文件、span 外 codec/config、无效 source SHA
或额外 repair tool 都是 violation。span/config/source 的 target-scope regression 会恢复 checkpoint 并以同一模型
fresh retry 一次，不计 validation revision；同一 checkpoint 再次失败则 `repair_scope_failure_count += 1` 并
fail-closed。额外 tool 或无 accepted patch 走独立的 stall retry。scope 计数与
“没有任何接受的 patch”的 `repair_stall_retry_count`/`repair_stall_failure_count` 分开，避免把越界修改和空转混为
同一种 provider 故障。

## 16. r25--r67 真实 Codex 改进历史

所有这些 run 都使用单一 pinned model/high、真实 Codex CLI 和生产 supervisor；synthetic 只是本地网页 fixture，
不是模拟 LLM。失败 run 同样保留，不能只挑成功样本。

### 16.1 r25--r33：从 LLM induction 转向 supervisor bootstrap

| run | Prompt / Guide | 本轮变化 | 结果 |
| --- | --- | --- | --- |
| r25 | v12 / v12 | one-shot induction、强制 lift shared markup、product-only 不建 plans | 仅 preflight ready，未形成真实 run 报告 |
| r26 | v13 / v13 | 固定六步 write direct path；确定性 maximal refinement；finish 扫 shared markup | 148.89s、1 tool、107,999 tokens；payload 覆盖 top-level `reason`，wire fail closed |
| r27 | v14 / v13 | select -> write 强制 fresh session；restart 保留完整 write prompt | 73.26s、0 tool；select 两次都未完成 direct evidence bootstrap |
| r28 | v15 / v14 | 明确 nested MCP 调用语法；JSON 只在最终 envelope 输出一次 | 214.32s、2 tools；错误 `switch_target` 结构被 Pydantic 拒绝 |
| r29 | v16 / v15 | 展开第一条 write MCP 精确调用 | 24.38s、0 tool；select evidence failure |
| r30 | v16 / v15 | 与 r29 完全同 prompt，仅 Luna -> Terra | 17.71s、0 tool；同样 select evidence failure，证明不是 Luna 单点问题 |
| r31 | v16 / v15 | supervisor 先注入 bounded select evidence | 50.33s、0 tool；到 write 后仍返回非法 switch payload |
| r32 | v17 / v16 | 关闭 unified_exec，尝试 native direct MCP | 63.75s、0 tool；三轮均未生成声明文件 |
| r33 | v18 / v17 | supervisor 在 LLM 前完成一次 induction/profile/relation/validation | 85.96s、4 tools、94,307 tokens；已写 3 个文件，但 finish 多出 `summary/risks`，wire fail closed |

r25--r32 说明继续扩写“如何调用工具”不能稳定解决 provider surface；r33 的关键转折是把可确定的 induction 和证据
准备从 LLM 移到 supervisor，LLM 只做 bounded semantic authoring。此后每个完成 lease 都要求 supervisor induction
恰好一次，LLM induction 必须为零。

### 16.2 r34--r37 Prompt A/B

r34--r37 使用同一 synthetic fixture、Luna/high、unified_exec 和 production flow；每轮都一次 supervisor induction、
零 LLM induction、零 validation revision并进入 staging。provider latency 仍有随机性，因此 wall time 只与 tools、
tokens 和 hard gate 一起解释。

| run | 核心变量 | agent time | tools | total tokens | command / MCP | 新增硬门 | 质量 |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| r34 v20/g18 | exact JSON；supervisor single induction；author 禁 induction/merge | 95.89s | 8 | 143,930 | 6 / 1 | 基础 staging gates | visible/holdout assert+RT 1.0 |
| r35 v21/g19 | zero-mandatory：one patch + one validate，无 shell | 36.66s | 2 | 54,416 | 0 / 1 | 与 r34 相同 | 全保持 1.0 |
| r36 v22/g20 | 加 evidence-backed URL shape，拒绝 unrelated apex/static | 59.13s | 3 | 47,241 | 1 / 1 | negative route 1.0 | assert+RT 仍 1.0 |
| r37 v23/g21 | route 只看 scheme/host/path，忽略 query/fragment | 50.35s | 2 | 56,214 | 0 / 1 | negative route、route stability 均 1.0 | 全部 1.0 |

r35 相对 r34 把 agent time 降 61.8%、tokens 降 62.2%、tools 降 75%，同时 hard gates 不变；这支持
zero-mandatory fast path。r36 增加真实 route specificity 后 wall 上升，不能用更少 tokens 推断更快。r37 删掉一次
shell，同时修正 query/fragment false negative，成为这组 A/B 中语义最完整且成本仍低的版本。其结论是：减少无关
探索比继续压缩几十个 static prompt 字符更有效；但不能为了少一次工具调用删除 route 或 validation hard gate。

### 16.3 r38：fixed-point 表象下的真实三字符 drift

r38 使用 BeachAudio 五个 visible captures。supervisor bootstrap 的原 codec hash 为
`7e883866acb306e1fc50439c042c83030f07a61440a9580f407434701cd27c2c`，在 LLM 编辑前已经 5/5 visible
assert + round-trip。Luna 随后使用 30 个 tools、2,310,956 tokens、620.77s，手工提升 `region_49.script`
中的共同 `<span>/<img>` markup；第一次 repair 在三个 JavaScript 字符串结束引号前各多写一个反斜杠：

```text
</span>\");          应为 </span>");
\" />\");            应为 \" />");
</span>!</span>\");  应为 </span>!</span>");
```

它只影响 visible capture IDs `2/4/5`，对应 SWDE page IDs `0216/0187/0055`。旧 validator 先报
`codec text fixed-point failed`，repair 没拿到逐页 anchor 证据，于是在巨大 resumed context 中反复猜测。v24 同轮
继续 historical validation 后，目标可以精确到：

```json
{"codec":"0.codec.html","kind":"historical_drift","field":"*","drift_kind":"anchor","reason":"anchor_missing","expected":"</span>\\\");","observed":"</span>\");","samples":[{"index":1,"capture_id":2,"url":"..."}]}
```

原 r38 artifact 保持不改；在诊断副本中只删除这三个反斜杠后，visible 5/5 assert、5/5 byte-exact round-trip，
fixed point、governance、semantic review 和 exact-equality gate 全通过。holdout 0200 为 ok；0238 仍是自然 drift，
符合“冻结最大观测模板、未来 drift 再修”，没有通过放松 stable literal 或扩大 rich var 掩盖问题。因此 r38 不证明
最大模板算法失败，证明的是旧 repair evidence 不够精确、resume repair 上下文过大。

### 16.4 r39--r45：跨模型 provider/tool stall 与新分类

| run | model | Prompt / Guide | elapsed | tools | tokens | 结果 |
| --- | --- | --- | ---: | ---: | ---: | --- |
| r39 | Luna | v23 / v21 | 144.64s | 1 | 118,636 | bootstrap codec 已有；三次 finish 仍缺 `0.py/router.py` |
| r40 | Terra | v23 / v21 | 63.56s | 0 | 63,922 | 同一 fresh fallback，仍缺声明文件 |
| r41 | Sol | v23 / v21 | 106.13s | 0 | 69,346 | 同一 fresh fallback，仍缺声明文件 |
| r42 | Luna | v24 / v22 | 41.60s | 0 | 32,668 | 新 validation-attempt 持久化生效，但旧流程仍耗尽三次缺文件验证 |
| r43 | Luna | v24 / v22 | 94.65s | 0 | 49,898 | unchanged-finish fresh retry=1；再次不改，明确 `author stall` |
| r44 | Terra | v24 / v22 | 28.16s | 0 | 26,377 | 独立 fresh fallback；同样 `author stall` |
| r45 | Sol | v24 / v22 | 73.06s | 0 | 43,296 | 独立 fresh fallback；同样 `author stall` |

七次运行都完成 preflight，使用 high、20171 proxy、required MCP 和 unified_exec；每次 supervisor induction=1、
LLM induction=0、validation revisions=0、staging=0。r39 的唯一 tool 是 command execution，不是有效 authoring；
r40--r45 为零 tools。Luna/Terra/Sol 三个独立 fresh run 呈现相同状态，所以当前 blocker 是 provider/tool-use
availability，不是某一模型的模板选择。继续盲目重跑只会增加 token 与 wall；下一次 BeachAudio fresh run 应等
provider surface 恢复，并以“是否产生 file patch/validate call”为首个诊断门。

### 16.5 r46--r51：provider 恢复、compact brief 与 router contract

| run | Prompt / Guide | 变化 | elapsed | tools / tokens | 结果 |
| --- | --- | --- | ---: | ---: | --- |
| r46 | v24 / v22 | 建立 provider-recovery controlled rerun，无代码改动 | 914.96s | 48 / 8,578 | select 成功；write transport error 后超时，部分文件已写，未 staging |
| r47 | v25 / v23 | compact author brief 首次运行 | 1.87s | 0 / 0 | evaluation workspace 非空，provider 未启动 |
| r48 | v25 / v23 | r47 同 hypothesis 重跑 | 1.87s | 0 / 0 | 同一非空 workspace fail-closed，暴露 preflight probe side effect |
| r49 | v25 / v23 | stdio probe 使用临时 artifact root | 1.86s | 0 / 0 | preflight ready；四 phase surface 精确匹配 |
| r50 | v25 / v23 | compact brief、prompt budget、markup samples、exact codec spans、无 author/repair MCP | 743.50s | 3 / 88,430 | 三次 file patch；router 非法拼接，三次 validation 后 fail closed |
| r51 | v25 / v23 | `router_contract` replace-entire-file repair target | 902.47s | 0 / 0 | select 900s、0 token timeout，尚未进入 repair |

r50 的 author prompt audit 是本轮最有信息量的成本证据：动态 prompt `11,576` bytes，brief `8,422` bytes，
重复率 `0.001423`、amplification `0.992285`，均通过预算；但实际模型仍把新的 router 代码追加成：

```python
_original_route = route
def route(...): ...
```

其中 `route` 尚未定义，且文件随后再次定义了另一个 `route`，导致历史 router load/route failure。r50 的
`validation-attempt-1/2/3.json` 已保存每次失败；当时 router target patch 尚未接入，所以 repair target page 为
空。v25 后续代码现在会把同类错误结构化为：

```json
{
  "kind": "router_contract",
  "file": "router.py",
  "required_export": "route_url",
  "allowed_scripts": ["0.py"],
  "sample_urls": ["https://example.com/items/001"],
  "expected_routes": [{"url": "https://example.com/items/001", "script": "0.py"}],
  "replace_entire_file": true
}
```

r51 是该修正的首次真实验证尝试，但 provider 在 select 阶段没有返回任何 event/token，不能算 repair 成功，不能
把 router contract target 的确定性单测误写成真实 LLM 修复成功。在 r51 检查点，最新真实 staging 成功仍为 r37；
r55 后续才以 synthetic fresh Sol 更新该结论，BeachAudio 仍未 staging。

### 16.6 r52--r60：fresh fallback、BeachAudio repair 与 raw-text 根因

r52--r60 全部使用本机 Codex CLI、reasoning `high`、`http://127.0.0.1:20171` 和单 run pinned model；没有第二个
LLM judge。Luna、Terra、Sol 是不同 evaluation ID、workspace 与 report 的 fresh runs，不是同一 run 内自动切换。
表中 tokens 是报告已完成 turn 可核算的 total；timeout turn 没有 `turn.completed` 时可能只留下 events/items，不能把
0 或较小 token 数解释为 provider 没有内部计算。

| run | model | 报告实际 Prompt / Guide | elapsed | tools / reported tokens | 结果 |
| --- | --- | --- | ---: | ---: | --- |
| r52 | Luna | v25 / v23 | 62.58s | 0 / 0 | select 60s stall 后调用 deterministic fallback，但 callback 参数签名错误，generation fail closed |
| r53 | Luna | v25 / v23 | 662.63s | 0 / 0 | select 60s timeout 后 `canonical_apex_route` fallback 成功；author 600s 仅 start events，timeout |
| r54 | Terra | v25 / v23 | 343.45s | 2 / 14,289 | select 成功；author 完成 1 command + 1 `file_change`，但 300s 未返回完整 turn/envelope |
| r55 | Sol | v25 / v23 | 47.31s | 1 / 46,118 | synthetic 完整 staging；一次 `file_change`，0 revision，visible/holdout 全硬门通过 |
| r56 | Sol | v25 / v23 | 1090.99s | 9 / 235,487 | BeachAudio 进入 repair；两次 validation 均为同一 5 targets，最终 600s timeout，未 staging |
| r57 | Sol | v26 / v23 | 700.60s | 9 / 386,121 | codec spans 已进入 repair；三次 validation 后仍为全五页 historical drift，未 staging |
| r58 | Sol | v26 / v23 | 1507.92s | 21 / 867,006 | 五次 validation，targets `5→3→3→3→2`；无改动 repair 浪费 revision，最终未 staging |
| r59 | Sol | v27 / v24 | 613.60s | 0 / 14,253 | preflight/select 成功；synthetic author 600s 只有 start events、0 tool/0 author token |
| r60 | Sol | v27 / v24 | 1.92s | n/a | BeachAudio preflight `ready`；没有 generation run，不能评价模板或 repair |

v26 保持 v25 的 static select/write `1163/1281` chars 与相同 SHA，新增信息放在按 target 生成的 codec-span repair
handoff，不让每个正常 turn 重付。v27 保持 select 不变，只给 write 常驻意图增加 107 chars，明确 actual-DOM 与
raw-text/embedded-data 边界；Guide v24 再按 topic 披露 `common_shape` 规则。v28 的 static prompt/Guide bytes 也与
v27 相同，只修动态 author/repair handoff。该演进把罕见修复细节留在失败时披露，而不是靠扩大常驻 prompt 解决。

r52/r53 文件名带 `v26`，但报告内可复核的 `preflight.prompt.profile` 与 turn metrics 均为 v25；r56 亦为 v25。
r57/r58 才是实际 v26。r52 的错误全文为
`_deterministic_select_fallback() takes 1 positional argument but 2 positional arguments (and 2 keyword-only arguments) were given`；
修正 callback 后，r53 的 select fallback count=1、strategy=`canonical_apex_route`，证明只在 Codex select timeout 且
deterministic evidence 完整时可绕过 provider select stall，author 仍必须由同一个 pinned 模型真实完成。

r55 是这一 fresh chain 的正对照。它完成一次 supervisor induction、零 LLM induction、零 re-induction，生成
`0.py/0.codec.html/router.py`；visible 5/5、holdout 2/2 的 assert/round-trip 与 exact field micro-F1 均为 1.0，
negative route 4/4、query/fragment stability 6/6，最终 staging/quality gate 均通过。该结果证明生产代码流程、
zero-MCP author brief 和 Sol provider 可以闭环，但 fixture 是 synthetic，不能替代 BeachAudio 复杂 repair 证据。

r57 的 codec span 已把五个初始 targets 各自锚定到当前 codec 的 start/end/SHA/excerpt；第一次 repair 后 target 从
5 个 maximality/semantic 项变为 `holes metadata references unknown hole path ['region_34']`，下一轮又变成五页共同的
三个 anchor drift。说明“告诉模型改哪里”比无 span 更精确，但不能弥补错误 target 语义或保证 patch 保留周边 literal。

r58 把这个问题暴露完整。attempt 1 的五个 targets 中包含
`region_49.script<img,span>`；报告显示该字段是 2794--2803 chars 的 YAHOO JavaScript，真实页面内容为
`setHeader("<span ...>")`、`setBody("<img ... />")`、`setFooter("<span>...")` 等彼此分离的 JS 字符串，而不是
HTML parser 下同位置的 DOM 子树。把它当 `must_lift_shared_markup` 后，模型拆解 script，随后出现
`region_49.zoom_image_attributes`/anchor/round-trip 连锁失败。attempt 2 与 3 的 codec SHA 同为
`56fef5a4...a435c`；两者之间的 repair turn 耗时 168.00s、102,066 tokens，只调用两个 MCP resource-list item、
没有 `file_change`。旧 supervisor 仍计入下一 revision，证明 progress 必须由文件与 tool telemetry 判定，不能信任
`finish` 文本。

因此 v27/v24 的修复不是放松“最大模板”：actual DOM 中重复的 shared structure 仍必须 lift；仅 raw-text/embedded
data 内的 tag-like 字符串保持 var。修复同时加入有序 `common_shape`、escape-aware codec span/raw offset、规范化
historical field path、mask-aware round-trip evidence、repair checkpoint/progress/stall telemetry。r59 在进入 author
前的 select 成功，但 author 600s 无 item/tool/token，属于 provider turn stall，没有实际覆盖上述 repair gate。
r60 只证明同一 v27/v24 fingerprint、Sol/high、proxy 和四 phase stdio preflight 在 BeachAudio 环境 ready。

r60 检查点的 v28 只修正动态 handoff 的工具真相：author/repair 明确没有 webarchiver MCP，不得再建议“按 prompt
命名调用只读 MCP”；static prompt 与 Guide content SHA 和 v27 相同，profile 因 handoff 契约变化升级。当时尚无
v28 fresh 真实 run；r61 后续以独立 Luna evaluation 补上成功正对照，而不是把 r59/r60 改名复用。

### 16.7 r61--r64：v28 正对照、target-local v29 与 budget fail-closed

r61--r64 均使用本机 Codex CLI、Luna/high、20171 proxy、独立 evaluation ID/workspace 和真实 production flow；
四次 preflight 均为 `ready`，没有第二个 LLM judge，也没有单 run 自动换模。

| run | fixture | Prompt / Guide | elapsed | tools / tokens | validation | 结果 |
| --- | --- | --- | ---: | ---: | --- | --- |
| r61 | synthetic | v28 / v24 | 64.83s | 1 / 28,800 | 0 failure / 0 revision | staging 成功；visible/holdout assert、round-trip、field、negative route 与 route stability 全为 1.0 |
| r62 | BeachAudio | v28 / v24 | 731.37s | 5 / 548,424 | 3 failure / 2 revisions | targets `2→1→2`；一次 stall retry 后仍无 accepted in-scope patch，fail-closed，未 staging |
| r63 | synthetic | v29 / v25 | 54.57s | 1 / 28,592 | 0 failure / 0 revision | staging 成功；与 r61 相同的全部质量 hard gates 为 1.0 |
| r64 | BeachAudio | v29 / v25 | 16.79s | 0 / 8,505 | 0 failure / 0 revision | author prompt `13,004>12,000` bytes，在 author turn 前 fail-closed，未 staging |

r61 首次给 v28 zero-MCP handoff 提供真实成功正对照。其 zero-target author prompt 为 3,931 bytes，Guide 1,771、
brief 670，repetition 0、amplification 0.977618；一次 patch 后即通过 staging。r63 在相同 synthetic fixture 上把
Guide 升到 v25：author prompt 4,047 bytes，Guide 1,887、brief 670，repetition 0、amplification 0.978245；agent
elapsed 从 r61 的 62.25s 降到 51.98s、tokens 从 28,800 降到 28,592，但 provider latency 有噪声，能下的结论只是
质量无回归和预算仍充足，不能把 10.26s 差值归因于 116-byte Guide 变化。

r62 的三个 validation artifact 分别报告 2、1、2 个 targets。前两轮是 generic-field resolution；第三轮进入
historical drift。当时 `Description` 同时有一个 `slot_absent` 与两个级联 `anchor_missing`，旧 reporting 的
non-slot 优先级把 causal slot 隐藏为两个 anchor targets；当前实现已改为同一 failure 有 `slot_absent` 时只报告该
slot，并用 marker span 定位，anchors 延后到重验证。之后两个 repair turn 都没有形成可接受变化，v28 的
checkpoint/stall gate 恢复 draft、fresh retry 一次，最终以
`file_change_must_succeed_exactly_once` fail-closed。它证明无进展 repair 不再白白消耗第三个 revision；但 v28
尚无 target-local span/config gate，不能把 r62 写成 v29 scope gate 的真实验收。

r64 的 preflight 与 select 正常，supervisor induction 也完成一次；六个 author targets 使 brief 达 9,627 bytes，
合成 prompt 13,004 bytes。程序记录唯一 violation `bytes=13004>12000` 后在 author tool call 前停止，因此报告中的
0 tool、0 validation failure、0 revision 是 budget gate 的预期语义，不是 provider stall。下一次 BeachAudio run
必须先缩短或确定性分页 author evidence，同时保持 12,000-byte fail-closed 门；r66 后续正是保持 cap、缩短 evidence
后的独立验证，不能通过静默截断 target 或放宽 cap 来制造一次“成功”。

### 16.8 r65--r67：budget 通过后的 scope gate 真实验证

| run | fixture | Prompt / Guide | elapsed | tools / tokens | author budget | validation / scope | 结果 |
| --- | --- | --- | ---: | ---: | --- | --- | --- |
| r65 | synthetic | v29 / v25 | 95.08s | 1 / 20,642 | 4,047 bytes，0 targets，pass | 0 failure / 0 revision | staging 成功；visible/holdout 全部质量 hard gates 为 1.0 |
| r66 | BeachAudio | v29 / v25 | 679.40s | 3 / 434,796 | 11,356 bytes，6 targets，pass | 1 validation failure；scope retry=1、scope failure=1 | EOF newline 越界后 fail-closed，未接受 repair、未 staging |
| r67 | BeachAudio | v29 / v25 | 716.49s | 10 / 433,134 | 11,356 bytes，6 targets，pass | 4 validation failures；3 accepted revisions；scope retry=1、scope failure=1 | EOF normalization 生效；后续非 EOF insert/delete 越界 fail-closed，未 staging |

r65 与 r63 使用相同 synthetic fixture 和 v29/v25 profile；r65 的 token 下降而 wall time 上升，仍只能视为 provider
latency/缓存差异，不能归因于 prompt 语义变化。r66 是 r64 的关键后续：budget 已通过，author 完成一次 patch 并
触发 validation；但 patch 在 `0.codec.html` 删除了 supplied target 范围之外的 EOF newline，精确报告为
`outside_repair_target_changed:0.codec.html:delete@43641:43642`。scope gate 恢复 checkpoint 并 fresh retry 一次，
第二次仍越界，随后 `repair_scope_failure_count=1` fail-closed。由于没有任何 repair 被 validation 接受，r66 只证明
target-local gate 能拒绝 EOF 范围漂移，不证明 BeachAudio 模板结构、字段提取或最终 round-trip 质量。

r67 保持 r66 的 author prompt/brief SHA 与预算数值不变，只带入 EOF normalization 修复。四份 validation artifact
均可审计，前三个 repair cycles 最终被接受并分别记录 revision 1/2/3，证明尾部 newline 不再造成假 scope failure。第四个
checkpoint 后，首次 repair 越界删除 `0.codec.html:delete@12484:12523`；scope retry 后有一次 unchanged stall，最终
repair 又在 `insert@12527:12527` 越界，因而 `repair_scope_failure_count=1` fail-closed。该 run 只验证 EOF
normalization 与 target-local 拒绝路径；没有任何最终 repair/staging 结果可用于断言 BeachAudio 模板质量。

## 17. 当前确定性复测与证据索引

当前共享工作树的 `site_ai_* + template_tree_* + codec_* + runtime_safety` 相关回归合计 992 passed；
`compileall` 与 `git diff --check` 亦通过。v25/v23 及 v29/v25 回归覆盖：self-sufficient author brief、prompt bytes/
repetition/amplification budgets、长值 SHA/first-difference metadata、deterministic target pages、router-contract
replace-entire-file、真实 MCP stdio probe、side-effect-free preflight、repair checkpoint/progress/stall 和 target-local
scope gate。上述计数是确定性测试结果，不把 r61/r63/r65 的真实 LLM 成功当作第二个质量 oracle。

v27/v24 后续回归面增加 raw-text/embedded-data exclusion、ordered `common_shape`、escape-aware codec spans、
mask-aware round-trip evidence、repair checkpoint/progress/stall 和失败 benchmark telemetry；v28 又增加 author/repair
zero-MCP handoff 一致性；v29/v25 增加 prompt budget fail-closed 与 target-local scope retry/failure 计数。r64
验证了 budget gate 的拒绝路径，r61/r63/r65 验证了正常 author/staging 路径；r66 验证了 scope gate 对 EOF newline
越界的拒绝路径；r67 验证 EOF normalization 后可接受 3 个 revisions，并最终拒绝后续非 EOF scope insert/delete。
r62 仍是 v28 stall 对照；r66/r67 均未 staging，不能冒充 BeachAudio 模板质量验收。

同一代码的 deterministic 数据集报告为
`.artifacts/codec-benchmark/report-maximal-k2-post-v24-v12.json`：四站 SWDE + 4 Dragnet cases，status `ok`，
elapsed `601.33s`，`uses_real_llm=false`；SWDE induction self-consistency/fixed-point/semantic fixed-point/governance
均 1.0，Dragnet evidence content recall/noise-free completeness/round-trip 均 1.0。最新专用 induction timing 为
`.artifacts/codec-benchmark/report-induction-post-v24-k2-k5-k10-v10.json`，详见 dataset 文档 §14。

r25--r67 主报告按文件名保存在 `.artifacts/site-ai-codex-eval/`；其中应优先审计：

- r33 supervisor bootstrap：`synthetic-terra-v18-guide-v17-r33-supervisor-write.json`；
- r34--r37 A/B：`synthetic-luna-v20-guide-v18-r34-real.json` 到
  `synthetic-luna-v23-guide-v21-r37-balanced-route-fastpath.json`；
- r38 root cause：`swde-beachaudio-luna-v23-guide-v21-r38-balanced-route-fastpath.json` 及对应 run-dir draft/audit；
- r42 validation attempt：`synthetic-luna-v24-guide-v22-r42-repair-targets.json`；
- r43--r45 author stall：`synthetic-luna-v24-guide-v22-r43-author-stall-retry.json`、
  `synthetic-terra-v24-guide-v22-r44-author-stall-fallback.json`、
  `synthetic-sol-v24-guide-v22-r45-author-stall-fallback.json`；
- r46 provider recovery：`swde-beachaudio-luna-v24-guide-v22-r46-provider-recovery.json`；
- r47/r48 workspace preflight failure 与 r49 side-effect-free probe：
  `swde-beachaudio-luna-v25-guide-v23-r47-compact-author.json`、
  `swde-beachaudio-luna-v25-guide-v23-r48-compact-author.json`、
  `swde-beachaudio-luna-v25-guide-v23-r49-preflight.json`；
- r50 compact author/router failure：`swde-beachaudio-luna-v25-guide-v23-r50-compact-author.json`；
- r51 router repair target timeout：`swde-beachaudio-luna-v25-guide-v23-r51-router-repair-target.json`；
- r52 fallback callback bug 与 r53 Luna author timeout：
  `synthetic-luna-v26-guide-v23-r52-select-fallback.json`、
  `synthetic-luna-v26-guide-v23-r53-select-fallback.json`；
- r54 Terra timeout 与 r55 Sol success：`synthetic-terra-v26-guide-v23-r54-provider-fallback.json`、
  `synthetic-sol-v26-guide-v23-r55-provider-fallback.json`；
- r56--r58 BeachAudio repair：`swde-beachaudio-sol-v26-guide-v23-r56-expanded.json`、
  `swde-beachaudio-sol-v26-guide-v23-r57-repair-spans.json`、
  `swde-beachaudio-sol-v26-guide-v23-r58-repair-rollback.json`；
- r59 v27/v24 preflight + provider stall：`synthetic-sol-v27-guide-v24-r59-preflight.json`、
  `synthetic-sol-v27-guide-v24-r59-progress-gate.json`；
- r60 BeachAudio preflight only：`swde-beachaudio-sol-v27-guide-v24-r60-preflight.json`；
- r61 v28/v24 synthetic Luna success：`synthetic-luna-v28-guide-v24-r61-preflight.json`、
  `synthetic-luna-v28-guide-v24-r61-real.json`；
- r62 v28/v24 BeachAudio repair-stall failure：`swde-beachaudio-luna-v28-guide-v24-r62-preflight.json`、
  `swde-beachaudio-luna-v28-guide-v24-r62-real.json`；对应 run-dir 保存三份 `validation-attempt-N.json`；
- r63 v29/v25 synthetic Luna success：`synthetic-luna-v29-guide-v25-r63-preflight.json`、
  `synthetic-luna-v29-guide-v25-r63-real.json`；
- r64 v29/v25 BeachAudio prompt-budget fail-closed：`swde-beachaudio-luna-v29-guide-v25-r64-preflight.json`、
  `swde-beachaudio-luna-v29-guide-v25-r64-real.json`；
- r65 v29/v25 synthetic Luna success：`synthetic-luna-v29-guide-v25-r65-real.json`；
- r66 v29/v25 BeachAudio EOF scope failure：`swde-beachaudio-luna-v29-guide-v25-r66-real.json`；对应 run-dir 保存
  `validation-attempt-1.json` 与 `repair_scope_retry/repair_scope_failed` audit events；
- r67 v29/v25 BeachAudio EOF-normalized scope failure：
  `swde-beachaudio-luna-v29-guide-v25-r67-eof-normalized-real.json`；对应 run-dir 保存四份
  `validation-attempt-N.json`、3 个 `validation_revision` 及最终 non-EOF scope failure events。

post-v24 顺序报告为 `.artifacts/codec-benchmark/order-invariance-post-v24-k2-k5-k10.json`：12/12 site-k rows
codec sequence byte/SHA exact equality，36/36 named order runs 通过全部 hard gates，204/204 页面 zero drift +
byte-exact round-trip；字段/hole/form signature 因完整 serialized codec bytes 相同而完全一致。精确 distinct-order
分母、报告 SHA 和成本见 dataset 文档 §14.5。

## 18. Live 自主探索评测（pixiv，r68 起）

2026-07-18 起新增 live fixture 评测线：不预置任何页面证据，只登记入口 URL；早期 r68–r87 的历史路径由
select 阶段真实 LLM 通过
有界 `fetch_live_url` MCP 工具自主探索站点（http 原始 HTML / browser 渲染 DOM 两种 transport），每次抓取
经真实 capture 通道落成 `get_urls + artifacts + get_captures` 行（含 started_at/finished_at 抓取时间戳），
induction 与全部确定性门继续只消费存量 capture。终点从 review staging 扩展到真实抓取落库：staging 通过后
harness 在隔离 workspace 内用 staged 包对真实 URL 执行（staging trial 语义，产生 site_ai_record_views），
并将 manifest.plans 注册进隔离库 crawl_plans、用 PlanRunner 立即跑一有界切片。仍不 promote。自 v38 起，
生产路径改为单一 autonomous build 会话；本节早期的 select/write/staging 分段描述均是历史记录，不能当作当前
LLM 的执行阶段。

### 18.1 固定参数（用户 2026-07-18 拍板）

- 模型 `gpt-5.6-luna`，reasoning effort **xhigh**（生产钉死值从 high 改为 xhigh；
  `selected_reasoning_effort_allowed` 预检同步）。luna 无 ultra；terra/sol 具备 low–ultra 全档（后续对比矩阵用）。
- 站点流量走 `http://127.0.0.1:20171`；匿名抓取（无登录态，无 R-18）。
- 目标：pixiv `tags/マリア様がみてる` 的 novels/manga/illustrations 三入口。
- 归档层级：小说全文完整保存；漫画/插画第一阶段完整元数据+原图 URL，第二阶段补原图二进制。
- 完全 LLM 自主探索：只给入口 URL；无预置证据、无 SELECT 证据预载路径（live 模式下 evidence bootstrap
  被探索取代，`inspect_select_evidence` 与 `fetch_live_url` 成功计数都可满足 select 证据门）。

以上“无预置证据/SELECT”描述只适用于早期 r68–r73。当前 v38/v33 评测先按真实被动调度抓取三个入口
（`discover=false`，不衍生 URL），再把这些 capture 作为 autonomous build 的起始证据；之后由同一 LLM 会话
自行补充详情/API/媒体证据。

### 18.2 历史机制（Prompt v30 / mainline 代码；legacy）

以下条目记录 r68–r87 使用过的渐进披露与 staged 兼容路径；生产主线已由 v38/v33 的单一 autonomous build
会话取代，保留这些内容仅用于解释历史报告和迁移决策。

- `fetch_live_url`（select 直连）：同 apex 门（registrable domain）、DB 计数预算（默认 40，跨 turn/重启不
  重置；软删除行也计入，重抓无法回收预算）、最小间隔节流（默认 2s）、代理取环境变量；成功落 COMPLETED
  capture+artifact，失败也落 FAILED capture 行；同 URL 重抓 supersede（软删）旧 live capture，保证 induction
  与 historical 验证每 URL 只见一个 DOM（最新渲染视图获胜），round-trip 一致性由此保住。
- `update_notes`（select 直连）+ 既有 `read_notes`：跨站点持久全局知识（scripts_root/site_packages/knowledge/）。
  旧 v30 的单文件 `global_notes.md`/≤4000B 全量替换仅保留在历史记录；当前目录入口与主题文件按需渐进读取，
  不设总字节上限。benchmark 在 run 前播种 approved，run 后只归档当前 Apex 的 candidate，避免站点发现污染后续
  网站的 approved prompt。
- live 模式 author 契约 = `supervisor_write` + `plans` 两个 guide topic 拼接（author 仍零 MCP，主动计划语法
  必须在契约内给足）；author brief 增加 `exploration` 节（≤10 行非 HTML capture 概要——即探索发现的 JSON
  API 证据——加 ≤1500 字符全局笔记）。12,000-byte author prompt hard cap 不变。
- select prompt（live 变体，自足）：探索纪律（http 优先、确认客户端渲染才用 browser、入口+代表详情页+
  翻页/JSON API 探测、禁止重复与批量）、证据底线（每页型 ≥2 个同构 HTML capture；JSON capture 不进
  induction 但作为 plans 证据，要求记录 API URL 形状/翻页参数/新鲜度排序）、笔记先读后写、决策协议不变。
- Playwright live 抓取超时提升到 90s（pixiv 经代理 networkidle 实测 ~28s，默认 30s 贴边）。
- 隔离协议不变：file SQLite、workspace 外置、fail-closed 语义、无第二个 LLM judge 全部保留；1538 项
  存量单测保持绿（新增 live-fetch 单测 12 项）。

### 18.3 历史确定性冒烟（scripted agent，先于 r68 真实 LLM run）

脚本化 agent_turn 走当时的 staged 兼容链（真实 pixiv 抓取经 20171 代理）：live fetch(http+browser)→真实 capture 落库
→supervisor induction→author scaffold+router+plans→draft validation→staging→live execution。该冒烟用于把
基础设施缺陷与 LLM 行为缺陷分离,暴露并修复了五个真实问题:

1. browser 30s 超时贴边(pixiv 经代理 networkidle ~28s)→ live overlay 设 90s。
2. 同 URL http/browser 双 capture 破坏 historical round-trip → `fetch_live_url` supersede 语义(软删旧 live
   capture,每 URL 只见最新 DOM;预算含软删行防重抓回收)。
3. 冒烟脚本 author 重试非幂等(write_stall retry 下重复 induce)→ harness 侧先查 codec 存在。
4. **机器派生 record_schema 把嵌入式 JSON 路径标成 required**(`_derived_record_schema` 用载体 hole 的
   presence 决定 requiredness;`__NEXT_DATA__` 载体永远存在 → 它投影出的每条 JSON 路径全部 required,
   包括 pixiv 每会话变动的 `~test.ab.*` A/B 旗标——同一 profile 明明测出 `present_on=1/2`,派生 schema 却
   要求必在,任何真实执行必然 `record_assert_fail`)。修复:embedded carrier 投影出的字段一律 optional
   (载体 presence 证明的是载体,不是每条路径);requiredness 只对普通 DOM var 生效。
5. **派生 meta 缺 runtime_asserts 导致契约默认 `body_not_empty=True`**,而详情页记录并无 body/content/text
   字段,即使修掉 #4 也会死在 "body is empty"。修复:机器派生 meta 显式发 `body_not_empty=
   schema 是否 require body 类字段`——机器派生断言必须对归纳样本自身可满足;LLM 作者显式授权的
   runtime_asserts 不受影响。

修复 #4/#5 后冒烟整链全绿:service staging→live execution passed(trial captures 2/2 ok、plans.py 真实打
`/ajax/search/novels` JSON API 存回 10 条含 updateDate 的条目、submit 5 详情 URL、2 条 site_ai_record_views
含 created_at 时间戳、crawl_plans active 且 next_run_at 已排程)。全部 1538+ 单测绿。

r68 起的真实 LLM live run 记录接续于此。

### 18.4 r68（Luna/xhigh，首轮真实自主探索）— 探索满分，败于 author prompt 预算门

`pixiv-luna-v30-guide-v25-r68-live-real`，2026-07-18。select 单 turn 442.8s,84 次工具调用,
1,876,525 input tokens(其中 1,757,952 cached)/13,869 output tokens。

**LLM 自主探索质量超出预期**(35 captures:14 HTML+18 JSON+3 JS bundle,27 成功 8 失败):

- 从三个 tag 入口出发,自行发现全部核心 JSON API:`/ajax/search/{novels,manga,illustrations}/TAG`
  (含 `order=date_d&p=N` 翻页与全部 query 旗标)、详情 `/ajax/novel/{id}`、`/ajax/illust/{id}`、
  媒体 `/ajax/illust/{id}/pages`。
- 为恢复 API 路由主动抓了 Next.js 页面 JS bundle(`pages/tags/[word]/[tagType]-*.js` 等)——
  从 bundle 逆向 route 模板,这是 prompt 里没教的策略。
- 每页型抓了 ≥2 个同构 HTML 详情页满足 induction 证据底线;重抓触发 supersede 语义正常。
- `update_notes` 写回 1161B 高质量跨站笔记(Next.js 原始 HTML 优先/route-specific JSON feed 恢复法/
  list-detail 分离+fetched_at/主动计划 page-1 降序水位停止法/induction 证据规则)——收割回 repo,
  r69 起自动播种。

select 后 supervisor write bootstrap 确定性链全部完成(induction+profile 2 markup+1 semantic targets
+3 codec spans+validation)。**败点=基础设施缺陷 #6**:author prompt 预算门 `bytes=14117>12000;
repetition_ratio=0.126>0.12`。归因:`_exploration_write_bootstrap` 把 10 行 non_html_captures
(capture_id+content_type+percent-encoded URL,日文 tag 编码后 3 倍膨胀)原样塞进 author brief
(exploration 节 3559B),同构 URL 行重复推高 repetition。author 零 MCP,capture_id/content_type
对它毫无用处——真正的信号只有解码后的 API URL 形状。

修复(代码级,非 prompt):exploration 节改为 `api_endpoints`(JSON-only、按 path 去重、URL 解码、
≤6 条)+ notes,整节 `_author_brief_exploration` 硬 clamp ≤1200B(notes 按剩余预算截断)。r68 实测
bootstrap 回放:14117→11817 bytes,repetition 0.077,零违规。新增单测覆盖(端点去重/解码/HTML 排除/
字节上限/notes 截断)。1591 项全绿。

### 18.5 r69(Luna/xhigh,修复后重跑)— 探索+bootstrap+author 全过,败于 restart 续写的 codec 冻结门

`pixiv-luna-v30-guide-v25-r69-live-real`,2026-07-19。select 探索再次高质量完成(36 captures,含
`/ajax/illust/{id}/pages` 媒体端点),author prompt 预算门通过(11823B,repetition 0.070——#6 修复生效)。
三 turn:select request_folder → write **request_restart**(理由:"The single required patch could not
match the supplied codec context")→ 续写 turn 完成 file_change 并 finish。

**败点=基础设施缺陷 #7**:`restart_write` 把续写前存在的**所有** codec 冻结为 byte-identical
(`protected_codec_signatures` 含 bootstrap 刚产出的 codec)。但 targeted_edit 模式下 AUTHOR BRIEF 本身
就要求对该 codec 做 markup/semantic/equality 目标编辑——author 第一 turn 因 apply_patch 上下文错位失败
请求 restart,续写 turn 正确完成了 brief 要求的编辑,却被 "restart continuation must preserve completed
codecs: 0.codec.html" 拒杀。两条指令互相矛盾,targeted_edit + restart 组合必死。

修复:冻结集改为「grant baseline 继承的 codec(append-only 包)+ 首 write turn 已完成修改的 codec
(相对 write baseline 已变)」;仍处 bootstrap 原始状态的 codec 保持可编辑(pending 的 brief 目标),
路径集不变/禁止 re-induction/finish 后完整验证三道门继续把关。restart prompt 同步声明可编辑边界。
配套测试更新(既有 overwrite/delete 冻结用例语义不变——那些模拟的是 write-baseline 后未再动的场景)。

### 18.6 r70(Luna/xhigh)— 网关退化假阴性:零工具调用,"MCP tools unavailable"

`pixiv-luna-v30-guide-v25-r70-live-real`,2026-07-19 01:59。select 两 turn 均 no_write,理由都是
"webarchiver MCP tools are unavailable",**全程零工具调用**,TTFT 543s(r69 同配置正常)。事后诊断:
- rollout 对比 r69:developer message、turn_context、world_state 逐字节相同——不是我方配置回归;
- 独立 stdio probe(r70 完整 env):select 相位 9 工具全部正常列出;
- 网关恢复后用**生产 argv 原样**(unified_exec + mcp_servers.webarchiver + env_vars)重放:模型正常调用
  `mcp__webarchiver__list_tools` 并列出全部 13 个 select 工具。
结论:上游网关(127.0.0.1:8317 后端)在该时窗内退化,模型侧看不到 MCP 工具面;属环境瞬态而非代码缺陷。
处置:同参数直接重试(r71)。附带发现:`--strict-config` 在本机 config.toml(含 `disable_response_storage`)
上必然失败,生产代码的 local_config_compat 降级路径每 turn 都在生效——工作正常,但意味着 strict-config
从未真正生效于本机评测。

### 18.7 r71(Luna/xhigh)— restart 修复生效,深入 validation repair,败于 repair 的 shell 禁令

`pixiv-luna-v30-guide-v25-r71-live-real`,2026-07-19 03:20。链路显著加深:select 探索(28 captures)→
bootstrap → author(request_restart:"marker context did not match" → 续写 turn 在 #7 修复下正常完成
codec 目标编辑+0.py+router.py)→ finish → **draft validation**。作者产出质量高:router 用
scheme/host/path 正则精确路由 `/artworks/N`、`/novel/show.php`、`/tags/*/{novels,manga,illustrations}`
三页型,codec url_patterns 一致,10 样本 induction。

validation 发现真实模板缺陷:historical round-trip 样本 [6,7,8,9] 在 `region_18` 锚点前出现
`<!--$--><!--/$-->`(React Server Components 水合注释,详情页有/tag 页无)→ 产出 1 个
historical_drift repair target(含 codec_span 精确 match_start/match_end)。这正是确定性门应有的行为。

**败点=基础设施缺陷 #8**:repair 相位提示词命令 "call file_change once...Never call command_execution",
但 repair turn 面对的是 72KB 单行 codec,target 只给 380 字符 excerpt——模型不 read 无法构造能匹配的
apply_patch hunk。实录:repair turn 1 盲改 apply_patch 失败 → 被迫用 shell(rg/sed)定位真实字节 →
补丁成功且落在 span 内,却因 `forbidden_repair_tools:command_execution` 整体丢弃;fresh retry 收到
"Call no other tool" 更强禁令 → 模型这次服从,盲 apply_patch 失败一次即放弃,finish 时零改动 →
`draft_unchanged` 失败收场。禁令制造了它自己要防的失败。

修复(与门的真实目的对齐):`inspect_repair_progress` 容忍 command_execution(shell **读**是构造合法
补丁的前提);shell **写**依然被既有门捕获——draft 变化必须恰好一次成功 file_change 且落在 target span
内,否则 `file_change_must_succeed_exactly_once`/scope 门照样拒绝。三处 repair 提示词同步改为
"先 shell 读 span 周围真实字节,再恰好一次 apply_patch,shell 永不写"。1591 项全绿。

### 18.8 r72(Luna/xhigh)— 网关 MCP 工具面再次对模型不可见(同 r70 类瞬态)

`pixiv-luna-v30-guide-v25-r72-live-real`,2026-07-19 05:51。select 两 turn 23.7s 内零工具调用即
no_write("mcp__webarchiver__read_notes and mcp__webarchiver__fetch_live_url are unavailable")。
独立最小探针(生产 argv,low effort,任务只有"调 list_tools 报数量")复现:模型回答"that tool isn't
available in this session"且 rollout 无 mcp_tool_call item——与 r71 时段同探针正常调用形成对照。
确认为上游网关(8317)对 MCP 工具面注入的间歇性丢失,非本仓代码回归(r70 同因)。

处置:新增 gated launcher(`$CLAUDE_JOB_DIR/tmp/r73_gated_launch.sh`):每 5 分钟跑一次最小 MCP 探针,
探针确认模型真实调用到 `mcp__webarchiver__list_tools` 后才启动 r73 正式 run(上限 18 次/90 分钟)。
教训:live 评测应在 preflight 增加"模型侧 MCP 可见性"探针(现有 preflight 只验证 stdio server 本身
可启动,不能捕获网关层丢失)。

### 18.9 r73 与持久化 gated 重启器

网关 MCP 不可见瞬态从 2026-07-19 05:51 持续到 12:59(7 小时)。12:59 探针转绿后 r73 自动启动,但正式
run 的 select 再次零工具 no_write——网关只恢复了一个探针窗口又立即退化(r73 后 low/xhigh 复检探针均
失败,排除 effort 相关)。r73 与 r70/r72 同签名,不计入模板/prompt 质量证据。

处置升级:`r74_persistent_launch.sh` 常驻重启器——每 10 分钟探针;健康即启动下一轮(r74 起顺序编号);
run 结束后按签名分类:`success` 停机、`gateway`(select no_write+零工具)自动换下一编号重试(≤5 次)、
`real`(其他任何失败)停机待分析。这样网关抖动不再消耗人工注意力,真实失败第一时间冻结现场。

（收口更新:常驻重启器随后连续探针 8 个周期(13:16–14:27)均不健康,按用户指示于 14:3x 停机收口;
r74+ 未启动。重启器脚本保留在 `$CLAUDE_JOB_DIR/tmp/r74_persistent_launch.sh` 可随时重启。）

### 18.10 历史收口总结(2026-07-19,r68–r73)

**目标回顾**:Luna/xhigh 完全自主探索 pixiv 三 tag 入口 → 生成包 staging → 隔离环境真实抓取落库。
六轮真实 run 尚未到达完整闭环,但每一轮失败都被精确归因并转化为平台修复;整条 live 链路的确定性
部分已由冒烟验证全绿。

**已达成**:

1. **live 评测基础设施全量建成**(§18.2):`fetch_live_url`/`update_notes` select 直连工具、supersede
   语义、笔记播种/收割、live fixture 编排(preflight→生成→staging 评估→live execution→双 gate)、
   select timeout live overlay 3600s。
2. **确定性冒烟整链绿**(§18.3):scripted agent 走当时的 staged 兼容链对真实 pixiv:staging→live execution passed
   (trial captures 2/2、plans 真实打 `/ajax/search/novels` JSON API、site_ai_record_views 落库带
   created_at 时间戳、crawl_plans 注册+排程)。终点语义(真实抓取落库+爬取时间+主动计划)已被
   平台层证明可达。
3. **五个真实平台缺陷被真实 run 揪出并修复**(#4–#8,§18.3–18.7):机器派生 record_schema 的
   embedded-required 矛盾、派生 meta 缺 runtime_asserts、author brief exploration 节超预算、restart
   续写 codec 冻结与 targeted_edit 互斥、repair 禁 shell 使大 codec 补丁不可构造。全部配套单测,
   1591 项全绿。
4. **LLM 能力信号明确为正**:r68 探索满分(35 captures 自主发现全部 JSON API+JS bundle 逆向路由,
   这是 prompt 没教的策略;笔记 1161B 高质量);r71 已深入 validation repair,确定性门正确抓到真实
   RSC 水合注释 drift(`<!--$--><!--/$-->`,详情页有/tag 页无)并产出精确 codec_span repair target。
   失败全部是平台门与瞬态,没有一例是模型不会做。

**未达成与阻塞**:

- 完整 staging+live-execution 闭环的真实 LLM run 尚无:r68/r69/r71 各倒在一个已修复的平台门;
  r70/r72/r73 倒在上游网关(8317)对 MCP 工具面的间歇性丢失(05:51 起累计 >8.5 小时不可用,仅
  12:59 恢复一个探针窗口)。网关瞬态签名固定:select no_write+零工具+"MCP tools unavailable",
  配置与正常轮逐字节无差异,最小探针可独立复现。
- 对比矩阵(luna/terra/sol × low–max/ultra)未开始——前置条件是流程闭环。

**复跑指引**(网关恢复后):

```
rtk proxy python3 scripts/benchmark_site_ai_codex.py --run --fixture live \
  --entry-url <入口1> --entry-url <入口2> --entry-url <入口3> \
  --proxy http://127.0.0.1:20171 --model gpt-5.6-luna \
  --evaluation-id <全新ID>
```

**制度化教训**:

- live preflight 的 stdio probe 只证明 MCP server 本身可启动,证明不了"模型侧工具可见"——正式 run
  前应加最小网关探针(生产 argv+low effort+一句"调 list_tools 报数量",看 rollout 有无
  mcp_tool_call item)。
- `--strict-config` 在本机 config.toml(`disable_response_storage`)恒失败,每 turn 都走
  local_config_compat 降级重试——工作正常但浪费一次进程启动,且 strict 校验从未真正生效。
- 失败分类要看签名不看结论:同是 "no_write",r70/r72/r73(零工具+unavailable)是环境,若带着工具
  调用与探索证据则是模型决策——混淆两者会把网关抖动误记成模型退步。

### 18.11 r74–r81：移除 mission、真实 passive seed 与模型侧 MCP 探针

用户进一步收紧输入契约：不得再有站点任务 `mission`；主题词必须是代码数据，除 apex、apex_id、入口 URL、
subject_term 等站点数据外，所有网站使用同一套 prompt。对应改动如下：

1. 删除 benchmark `--mission`，将测试主题词配置为代码映射并写入 apex 结构化数据；select prompt 最终以
   `TARGET CONTEXT` JSON 拼接，明确 subject_term 仅用于内容相关性筛选，绝不是指令。
2. `CORE_MISSION`/`SELECT_MISSION` 改为通用 policy；删除 generation guide 的 `mission` topic、tool enum 和
   select phase allowlist，冻结为 prompt v32/guide v27；后续 guide v28/v29 仅补充通用运行接口说明。基础 prompt 不含
   Pixiv、主题词或历史站点词汇。
3. LLM reference tree 改为显式 allowlist，只复制实际运行接口、脚本 scaffold、prompt/guide 和必要 runtime；
   不复制 benchmark、评测报告、旧 package、配置或凭据。审计未发现 mission、Pixiv、主题词、BeachAudio 泄露。
4. 代理不再经 prompt 暴露地址。数据库代理池登记 20171，`list_fetch_routes` 只返回 direct、pool:auto 与匿名
   route id；`fetch_live_url` 可自行选路由并支持跨域 API/媒体、HTTP/browser 与真实 capture 时间戳。
5. 全局单文件 notes 改为 approved/candidate knowledge 目录：入口 index 小而稳定，模型按需渐进读取子文件，
   只能写 candidate；每轮结束收割候选，不会直接污染后续批准 prompt。

r74/r75 暴露隔离 workspace 未激活复制的 `scripts.system` runtime，随后以显式 runtime activation 修复。
r77 首次跑通三个真实 passive seed，随后新增的 Luna/xhigh 模型侧 MCP 探针在 600 秒内只有
`thread.started/turn.started`、零 token/零 item/零工具；这证明 stdio server 健康不等于模型实际看见工具。

r78 使用 v32/v27，新 mission-free 流程在第三个 passive seed 首次 TLS 超时后连续命中 rate limit；harness
立即重试而不等待 `retry_after_seconds`，把三轮尝试额度耗在零发送结果上。通用修复是在真实 passive frontier
返回限速时等待其窗口并审计累计等待秒数，再进入下一次尝试。对应单测覆盖 sweep rollover、等待与 discover=false。

r79 验证该修复：三个入口 3/3 成功，数据库仍只有三个 seed URL，未做 discover fanout。之后 Luna/xhigh MCP
探针再次 `request_started=true`、`response_observed=false`、`zero_progress_timeout=true`，600 秒零 token/零 item/
零工具。额外用同一 Codex CLI、同 Luna/xhigh 做无 MCP 的 90 秒最小结构化调用，签名完全相同。因此当前阻塞是
整个上游 Luna 响应通道零进展，不是 MCP 注入、proxy pool 或 v32 prompt；r77/r79 均不能计入 prompt 质量样本。

r80 在相同三入口和代理池配置下再次完成 passive seed 3/3；模型侧探针将 watchdog 收紧为 180 秒，仍为
`request_started=true`、`response_observed=false`、`zero_progress_timeout=true`，没有任何 token、item 或工具调用。
这次结果同样只记录为 provider 可用性阻塞，不计入生成质量样本；180 秒只约束探针，不约束后续真实探索。

r81 使用 v32/guide v28 复核当前工作区：preflight 全部 ready，三个入口再次 3/3 passive capture，URL 总数仍为 3、
discover fanout 为 0；Luna/xhigh 探针随后仍在 180 秒零 token/零 item/零工具。reference allowlist 本身未命中
Pixiv、主题词、代理端口或旧任务文本。guide v29 在该次运行后补充 active plan 的 `FetchResponse.body` 与
`store_artifact` 二进制持久化接口，因此 r81 仍只属于 v28 provider-availability 样本，不能冒充 v29 生成质量样本。

随后 v33 只增加一条通用泄露边界：live SELECT 使用 MCP 探索，shell 读取仅限 cwd reference tree 的缺失接口核对，
不得访问父目录、绝对路径、旧评测或旧站点包；Codex 子进程 cwd 同时固定到该 root，并移除 `PWD/OLDPWD` 路径提示。
JSONL telemetry 不保存命令原文，只记录越界原因计数；命中 `..`、越界绝对路径、`.artifacts/.codex`、旧评测/
配置等标记时 turn fail-closed。站点数据和主题词仍只来自代码注入的 untrusted JSON。reference v2 的 README
也纳入内容 fingerprint，不再有一个未哈希的入口说明文件。

### 18.12 历史可复现状态与下一步 gate（v33/v29；legacy）

- 全量 pytest 在 mission surface 移除后通过；后续 passive wait、probe diagnostics、TARGET CONTEXT、meaningful-field/
  media gate 与 live prompt
  fingerprint 的定向测试继续通过。`compileall`、`git diff --check` 通过。
- preflight report 现在分别记录 static select、live select、write 和完整 guide 的版本/hash/bytes；不能再用 static
  select hash 代替实际 live prompt 身份。
- 网关恢复后的下一轮必须使用全新 evaluation ID。只有模型探针真实成功调用 `list_fetch_routes` 才进入正式
  select；正式 trace 需要检查三类入口、详情/API/媒体探索、candidate knowledge、完整内容/metadata/media/
  crawl timestamp、active plan 决策、staging live checks 和隔离 live execution。
- Luna/xhigh 完整 staging+live execution 闭环前，不启动 Luna/Terra/Sol 与 effort 对比矩阵。
- AUTHOR BRIEF 使用 `webarchiver-site-ai-author-brief-v3`：保留字段级 codec span、API/媒体/抓取时间和候选
  知识，按剩余 prompt 空间动态压缩探索 dossier；核心证据超限时 fail-closed。普通 HTML artifact 不再满足
  `expect_media` 的媒体门，必须有非 HTML artifact ref 或声明的媒体字段。
- prompt fingerprint 记录 static select、live select、write 和完整 guide 的精确 bytes/hash；plans topic 仅在
  API/feed 证据存在时披露，并明确二进制应通过 `store_artifact` 保存 artifact id，而不是内联到记录。

### 18.13 v33/v29、r82 与同轮数据完整性门（历史）

在 r81 后完成三组通用收口，不包含任何 Pixiv 专用生成指令：

1. **读取边界可审计**：live SELECT 明确只可在 cwd reference tree 内按需核对接口；Codex 子进程 OS cwd 与
   `--cd` 同时指向该 root，并删除 `PWD/OLDPWD`。reference v2 将 `AGENT_REFERENCE.md` 纳入文件 hash。JSONL
   telemetry 只保存越界原因计数，不保存命令原文；父路径、越界绝对路径、`.artifacts/.codex`、旧评测和本地
   配置路径会使 turn fail-closed。
2. **active plan 接口补全**：guide v29 精确说明 `FetchResponse.body`、`status_code/content_type/cookies` 和
   `store_artifact`；只有 API/feed 证据存在才披露 plans topic。后续 live gate 要求计划不只是返回 completed，
   还必须产生 fetch、当前轮 capture 或 record 增量，并验证周期计划实际写入 `last_run_at/next_run_at`。
3. **live 数据绑定当前轮**：声明 URL 必须产生本轮新增的 completed 2xx capture；record 必须属于当前
   `site_package_id/staging` 且本轮新增或更新，旧记录和旧时间戳不能兜底。required field 逐 record 非空；source
   captures 必须真实存在、成功且属于当前 apex。`expect_media` 还要求当前轮 capture 可追溯的真实 artifact、
   非 HTML bytes，并由 media MIME 或文件签名确认；普通 useful HTML、虚假 capture/artifact id 均失败。
4. **knowledge 生命周期隔离**：approved 输入只复制目录内常规 Markdown，明确跳过保留的 `candidate/` 命名空间
   和 symlink，且不设总字节上限；round 结束只收割当前 `apex_domain_id` 的 candidate 主题，不再把 approved
   `index.md` 或其他 Apex 候选混入归档。没有候选主题时报告 `harvested=false/changed=false`，避免空轮次伪装成
   全局 prompt 更新。候选仍需选择性 review/promotion 后才进入后续网站的 approved 渐进式知识入口。

当前 prompt fingerprint 为：static select `1163B`、live select `2763B`、write `1488B`、完整 guide topics
`16973B`；AUTHOR 仍按实际剩余空间压缩 exploration dossier，最大输入门为 `12000B`（等于上限合法）。全量
pytest、`compileall`、`git diff --check` 均通过。

r82 使用全新 workspace 和 `gpt-5.6-luna/xhigh`：preflight ready；三个入口 passive capture `3/3`，
`discover=false`、URL 总数 `3`、无重试等待；reference v2 共 `72` 个已哈希文件，禁用词扫描无命中。模型侧
180 秒探针仍为 `request_started=true`、`response_observed=false`、`zero_progress_timeout=true`，只有
`thread.started/turn.started`，0 token、0 item、0 tool，且 `filesystem_boundary_violation_count=0`。报告：
`.artifacts/site-ai-codex-eval/pixiv-luna-v33-guide-v29-r82-live-real.json`。因此 r82 仍是 provider availability
失败，不是 prompt、MCP、代理池或数据门失败；在 Luna 完整 staging + live execution 前继续不启动模型/effort
对比矩阵。

r83 在同一 v33/v29 prompt 和全新 workspace 上复核了本轮 knowledge 边界修复：preflight ready，三入口 passive
capture `3/3`，`discover=false`、URL 总数仍为 `3`；Luna/xhigh 模型侧探针再次在 180 秒内只产生
`thread.started/turn.started`，0 token、0 item、0 tool，`filesystem_boundary_violation_count=0`，所以未进入
正式 SELECT。报告：`.artifacts/site-ai-codex-eval/pixiv-luna-v33-guide-v29-r83-live-real.json`。本轮同时验证
approved seed 会排除 `candidate/` 与 symlink，harvest 只归档当前 Apex candidate，空候选报告
`harvested=false/changed=false`；这不改变 provider availability 的结论，也不启动模型/effort 对比矩阵。

r84 首次暴露 passive retry 的通用调度缺陷：前两条入口已成功后仍在后续轮次被重新选择，各自重复 3 次，第三条
连续 TLS handshake timeout，最终 passive fail-closed；报告已包含空 candidate harvest 的完整结果。修复为让
`FrontierRunner.run_next`/`ArchiveService.run_next_frontier` 接受调用方排除集合，并让 passive seed 同时排除已成功
及已耗尽重试的 URL。r85 复核后三条入口均一次成功（`attempt_counts={1:1,2:1,3:1}`、`results_count=3`、
`url_count_after=3`、`discover_disabled=true`），随后 Luna/xhigh 探针仍在 180 秒内零 token/零 item/零 tool。
报告：`.artifacts/site-ai-codex-eval/pixiv-luna-v33-guide-v29-r85-live-real.json`。因此调度与数据边界已通过
真实网络轮次验证，当前唯一阻塞仍是上游 Luna 响应通道，模型/effort 对比矩阵继续不启动。
历史健康对照 r68 的原始 Codex rollout 在约 9.5 秒出现首个 reasoning item、约 12.7 秒发出首个工具调用，
所以 180 秒探针远高于已观测健康 TTFT；r83/r85 的全窗零 item 不是正常 xhigh 思考延迟。

r86 继续使用全新 workspace、同一 v33/v29 和 Luna/xhigh：三入口 passive 各一次成功，URL 总数 `3`；模型侧
探针仍为 `request_started=true`、`response_observed=false`、`zero_progress_timeout=true`，180 秒零 item/零 tool，
文件边界违规 `0`。额外用本机 Codex CLI `0.144.5` 在 `/tmp`、无 MCP、无项目内容下请求同一 Luna/xhigh，约
180 秒也只有 `thread.started/turn.started`；8317 网关 `/v1/models` 同时明确列出 `gpt-5.6-luna`。报告：
`.artifacts/site-ai-codex-eval/pixiv-luna-v33-guide-v29-r86-live-real.json`。因此模型别名存在，阻塞进一步收敛到
本机 8317 后方的 Luna provider/credential retry 通道；项目 prompt、MCP 注入、reference、proxy pool 与 passive
调度均没有进入故障路径。

### 18.14 v34/v30、contract 渐进披露、r87 与 deterministic live gate（历史）

本轮把 live check 的平台派生信息加入 WRITE bootstrap，而不是让作者猜内部 record 名称：induction 后按实际 codec
治理结果生成 `live_check_contract`，AUTHOR BRIEF 只披露 `page_type`、每个 `record_type` 和最多三个可用于检查的
schema 字段；完整 codec 仍由 staging governance/extraction 负责。guide v30 要求作者从该 contract 复制类型、
页面类别和字段，业务 URL、媒体要求、抓取时间、active plan 仍由 LLM 根据证据决定。prompt fingerprint 为 static
select `1163B`、live select `2763B`、write `1488B`、完整 guide `17473B`；profile 为 v34，guide 为 v30，生产
prompt/reference 禁词扫描无命中。

deterministic `scripts/dev_live_smoke.py` 走真实 Pixiv 网络和 20171 代理池：route list 后先用池默认 route，失败时
重新列 route 并允许 direct fallback；两条 detail capture、codec induction/validation、staging、live execution 和
active plan 全部通过。live check 从派生 contract 得到 `record_type=type-0`，当前轮产生 capture、record 和时间戳，
plan 实际写入 `last_run_at/next_run_at`，最终 `passed=true`。

r87 使用全新 evaluation ID、三条指定 tag 入口、`gpt-5.6-luna/xhigh`、无 live fetch 数量上限和 20171 代理池。
报告 `.artifacts/site-ai-codex-eval/pixiv-luna-v34-guide-v30-r87-live-real.json` 显示：三入口均一次成功、HTTP 200、
`discover=false`、URL 总数 `3`；preflight、MCP stdio surface、reference 72 文件和文件边界审计均通过。随后模型
可见性探针确实启动 Luna，但 180 秒仅有 `thread.started/turn.started`，`response_observed=false`、0 token、
0 tool、`filesystem_boundary_violation_count=0`，因此未进入正式 SELECT、staging 或 live execution。r87 是
provider availability 样本，不计入 prompt 质量；Luna 完整闭环前仍不启动 Terra/Sol 或 effort 矩阵。全量
pytest、compileall、`git diff --check` 在 v34/v30 代码上通过。

### 18.15 autonomous v38/v33、r90 与当前基线

生产主线现为：`run_agent_generation -> _run_autonomous_generation -> drive_autonomous_session -> supervisor.build`。
Host 只负责在隔离 workspace 创建 draft、注入代码拥有的 apex/入口/主题上下文，以及最终确定性复验和
staging/live execution；LLM 在同一个 Codex 会话里一次获得 evidence、live fetch、knowledge、codec、文件和
draft validation 全套工具，自主决定探索、写入、验证和修正顺序。模型可见的 autonomous wire 不再暴露 phase；
内部 `build` 仅用于 host/MCP 兼容路由。旧 SELECT/WRITE/REPAIR 驱动只允许 legacy 测试显式启用，生产 transport
不得回退到该路径。

当前 fingerprint 为 `site-ai-agent-autonomous-v38` + `site-ai-generation-guide-v33`：autonomous build prompt
`4267B`，guide topics 合计 `11246B`；兼容字段中的 select/live-select/write 当前都指向同一个 build prompt，
不代表模型被分成三个阶段。Prompt 保持站点无关，`apex/apex_id/entry_urls/subject_term` 仅由代码拼接；代理端口
不进入 prompt，LLM 只能通过 route-list 工具选择 `direct`、`pool:auto` 或不透明 route id。

r90 使用当时的 autonomous v35/guide v31、全新 workspace 和 `gpt-5.6-luna/xhigh`。报告：
`.artifacts/site-ai-codex-eval/pixiv-luna-autonomous-v35-guide-v31-r90-live-real.json`；对应 rollout：
`/root/.codex/sessions/2026/07/20/rollout-2026-07-20T11-08-25-019f7f36-7d67-7293-b3f7-da3328ef035c.jsonl`。
单一 build turn 运行约 `1314.5s`，报告约 `3.57M` tokens（其中约 `3.23M` cached），共 100 次工具操作：
77 MCP、21 shell、2 file changes；包含 11 次 live fetch、8 次 codec induction、10 次 codec validation、
2 次 `validate_draft`。模型生成 `0.py`–`4.py`、对应五个 codec、`router.py` 和 `plans.py`，覆盖三类列表、
小说详情、artwork 详情和周期发现计划。

r90 未成为完整 staging+live 成功样本：子 Codex 按 workspace `AGENTS.md` 强制读取 `/root/.codex/RTK.md`，旧审计
把这一次简单只读操作误报为 `codex_state_path`，Host 因而 fail-closed。该误报已修为只允许精确的
`/root/.codex/RTK.md` 简单只读命令，仍拒绝其他 `.codex`、config、session、credential、重定向、复合或写操作。
因此 r90 证明了单会话自主生成可以完成深度探索与多 codec package 构建，但没有证明最终 staging/live execution
通过。

r90 同时暴露三类通用质量缺口，均按站点无关方式收口到 v38/v33：

1. `meta_content`、`link_href`、`*_items`、CSS-like 等 markup 派生字段不能因 round-trip 成功就视为语义完成；
   draft validator 现在要求有用字段语义重命名，无关导航/布局/analytics/auth/challenge 变为 non-stored/opaque。
2. detail live check 新增 `page_role` 与 `primary_content_fields`：详情必须声明 codec schema 中真实的 reader-facing
   body、结构化内容或核心媒体；仅 title/summary/OG/Twitter/document metadata 会被拒绝，且 strict draft gate 会在
   routed historical samples 上逐条执行 extraction 证明主内容非空。
3. media URL 不是二进制归档。若核心媒体必须保存，crawler/plan 必须通过公开 runtime fetch/store 接口保存 bytes，
   将 `artifact_id` 写入该记录的 `artifact_refs`，并由 live gate 校验本轮非 HTML artifact、MIME/文件签名和记录绑定。

r91 必须使用 fresh workspace 在 v38/v33 上重新执行三入口 passive capture、单一 autonomous build、staging 和 live
execution，并复核详情主内容、敏感嵌入路径、媒体 bytes、分页/新鲜度和 active plan 完整性。本文最后更新时 r91
尚未完成，因此没有 r91 成本、质量或成功结论；Luna/Terra/Sol 与 effort 对比矩阵仍应等待一个真实完整闭环后再启动。

### 18.16 r100-r104 的真实闭环结果与本轮终止点

本节覆盖 r100 至 r104 的实际结果，并取代前文“下一轮尚未完成”的临时状态。按照本轮最后约束，r104 之后不再启动新的
LLM 评估、不再继续网站探索，只做结果审计、文档固化和聚焦测试。所有正式生成均使用真实 Codex CLI、单一自主会话和
代码注入的站点上下文；没有把网站任务拆成由 Host 驱动的 SELECT/WRITE/REPAIR 阶段。

| run | 模型/effort | profile/guide | 总耗时 | token | 工具调用 | staging | live/plan 结果 |
| --- | --- | --- | ---: | ---: | ---: | --- | --- |
| r100 | Sol / xhigh | v45 / v38 | 约 6840 s | 22,683,283 | 265 | pass | 3 个 live check 全失败，records=0；plan 新增 85 URLs，无 capture/record 增量 |
| r102 | Luna / xhigh | v47 / v40 | 约 1685 s | 9,867,628 | 193 | pass | 4 个 source-capture provenance mismatch 在 live 前阻断；records=0 |
| r103 | Luna / xhigh | v47 / v41 | 约 1529 s | 8,973,654 | 125 | pass | live 因 naive/aware datetime 比较 TypeError 全失败；plan 因 `INTEGER` custom column type 失败 |
| r104 | Luna / xhigh | v49 / v42 | 总计 7235.66 s（agent turn 7192.94 s） | 11,490,002 | 251 | pass | 4/4 live check 全失败；plan 运行但没有 record/capture 增量；最终 status=`failed` |

r100、r102、r103、r104 都出现同一类重要分离：`validate_draft` 和 staging gate 可以通过，但真实 live execution
没有产生可用记录。因此这些运行不能被记为“网站脚本生成成功”，也不能作为后续模型/effort 质量比较的通过样本。四轮
最终存储记录均为 0，且都没有形成可复用 candidate knowledge。Luna 完成一个真实的 staging+live 通过样本之前，仍不启动
Luna/Terra/Sol 或 low/medium/high/xhigh/max/ultra 的成本质量矩阵。

### 18.17 r104 的输入、探索和自主会话轨迹

**运行配置。** r104 使用 evaluation id
`pixiv-luna-autonomous-v49-guide-v42-r104-live-real`，模型为 `gpt-5.6-luna`、reasoning effort=`xhigh`，provider 为
本机 Codex CLI（版本 `0.144.6`），MCP 走 unified-exec。第一次 CLI 启动因本机配置中存在未知字段而失败，兼容性重试后
成功；这不是模型自动降级，模型仍是 Luna/xhigh。总 wall time 为 7235.656915 秒，报告和 rollout 分别为：

- report：`.artifacts/site-ai-codex-eval/pixiv-luna-autonomous-v49-guide-v42-r104-live-real.json`
- rollout：`/root/.codex/sessions/2026/07/22/rollout-2026-07-22T02-15-27-019f879b-43eb-7e02-ac27-7c32281b79b6.jsonl`
- 隔离运行目录：`/root/python_project/.webarchiver-site-ai-runtime/2d0b4cb4696f4a25b3e36d36e2080c0c`

模型侧是一个 build turn、一个自主工具循环和一个最终 finish envelope；legacy select/write/repair turn 数为 0。共记录
251 个工具调用（MCP 146、shell 96、file change 9），累计 token 为 11,490,002，其中 cached input 10,155,520、
uncached input 1,198,000、output 136,482、reasoning output 19,556。发生 8 个工具/命令失败，但没有触发新的模型阶段；
`validation_revisions=0`，finish 后 Host 才进行 staging/live，失败结果没有回送同一模型会话。

**被动入口。** 代码注入的三个入口是：

```text
https://www.pixiv.net/tags/マリア様がみてる/novels
https://www.pixiv.net/tags/マリア様がみてる/manga
https://www.pixiv.net/tags/マリア様がみてる/illustrations
```

三个入口均一次 HTTP 200；`discover=false`，被动调度没有从入口衍生 URL，入口 URL 总数保持为 3。主题词只在代码拥有的
apex context 中注入，LLM 没有收到名为 `mission` 的任务字段，也没有收到代理地址。

**LLM 自主探索。** LLM 调用 `fetch_live_url` 13 次，其中成功 5 次，capture id 为 4、5、6、12、13；失败 8 次，
包括错误的小说 id 导致 404（capture 7）、后续连接/超时失败（capture 8-11）以及 3 次 route unavailable（没有产生
capture row）。数据库最终有 17 行 capture：1-6、12-13 和 14-17 成功，7-11 失败；14-17 是 Host 在 finish 后执行
staging/live 的 JSON/API capture，不应算作 LLM 13 次探索的成功结果。LLM 实际使用了代理池，但 rollout 和模型可见工具
输入中没有代理端口、代理 URL 或凭据。

模型生成了四组 crawler/codec pair 及 `router.py`、`plans.py`：

- illustration：capture `[3, 4]`
- manga：capture `[2, 12]`
- novel：capture `[1, 13]`
- artwork detail：capture `[5, 6]`

没有生成可工作的 novel detail route。codec induction 共 8 次：前 4 次因遗漏 `output_path` 失败，后 4 次成功。模型随后
通过 `canonicalize_codec`、局部 contract 修复和 bounded `data-wa--assert-depth="none"` scope 处理了 meta wrapper、
逗号/括号、fixed-point、runtime-enrichment 字段重叠等错误；这说明自主会话确实能探索、编辑和迭代，但也暴露出当前
codec 编辑接口容易诱导大范围手工修补。

### 18.18 r104 的验证、真实失败和数据完整性审计

**静态/历史验证。** 最终报告显示四个 codec 的 `validate_codec` 均为 `ok`，8/8 historical runtime checks 通过，
`validate_draft=status=ok`，staging gate 通过，`repair_targets_total=0`，`semantic_review_targets` 为空。这个结果不能直接
解释成语义完整：四个 codec 的 `field_key_count=0`，8 个 visible sample 的 `extracted_field_keys=[]`，listing mask
count 为 6、detail mask count 为 8。也就是说，过宽的 `assert-depth=none` scope 把结构性残留隐藏在 round-trip 成功
之下，形成了静态验证假阳性。

**真实 live execution。** 四个 live check 全部 `record_count=0`，没有当前轮新增 record，也没有可信的 record timestamp：

1. illustration、manga、novel 三个 listing check 均失败于 `record_view body is empty`。对应 crawler 只写入语义 enrichment，
   没有写入与 `body_not_empty=true` 一致的 body/content/text。
2. artwork detail check 失败于 `record_view is missing required fields`，主要缺少 `creator_name` 和 `tags`；该请求还经历一
   次 rate-limit retry，等待约 25.51 秒。
3. artwork check 声明的 URL 属于 capture 5，却把 source captures 写成 `[5, 6]`；capture 6 是另一 artwork。这是通用的
   record-to-capture provenance 风险，不能靠“同一页面类型”兜底。
4. `expect_media=true` 没有得到本轮非 HTML artifact 或真实媒体 bytes；只有媒体 URL 不能算归档媒体，`artifact_refs` 也没有
   可验证的 bytes 绑定。

从隔离 draft 复核到的通用代码缺陷是：`0.py`、`1.py`、`2.py` 的 `record_view` 缺 body，`crawl_timestamp` 可回退到
`datetime.now(UTC)`；`3.py` 的 `tags` 可为空，creator 解析脆弱，媒体 URL 正则包含过度转义的 `\\.`，并只保存 URL、没有
调用公开 runtime 的 bytes fetch/store。详情页面也没有 reader-facing novel body。这些缺陷解释了为什么 historical
projection 能通过而真实 live gate 仍全部失败。

**主动计划和 bookkeeping。** 模型生成并实际执行 `plans.py:incremental_discovery`，interval 为 21600 秒，计划状态为
`rescheduled`。本次执行做了 3 次 fetch，产生约 116 个候选 URL（数据库 id 11-126），但没有新 capture 或 record，
`record_delta=false`。计划只提交 artwork URL，跳过 novel detail；固定 page 1-20 循环、只保存 cursor，没有实体级记录、
freshness、幂等键或稳健的失败/限速退避。执行失败后 package 仍停在 `staging`，trial 仍是 `running`，acceptance 仍为
`not_evaluated/no_trial_urls_executed`，与报告中已发生的四次 trial failure 不一致。这是 controller finalize 路径的通用
bookkeeping 缺陷，而不是 Pixiv 特例。

**knowledge。** 本轮没有调用 `update_notes`；harvest 结果为 `no_candidate_knowledge`，全局、局部和 failure notes 只有
标题，没有可供后续网站复用的验证结论。提示词虽已允许渐进式 approved/candidate knowledge，但没有把“实质修复后必须更新，
若无候选必须写明原因”做成 finish gate。

### 18.19 泄露和协议审计

对最终报告、rollout 以及模型工具输入（排除加密 reasoning）进行只读审计，结果如下：

- `filesystem_boundary_violation_count=0`；没有访问父目录、旧 evaluation、旧 package、仓库绝对路径、数据库环境变量、
  registry scan 或凭据。
- 未命中 `20171`、`127.0.0.1`、代理 URL、代理凭据、`OPENAI_API_KEY`、旧 evaluation id 或旧 runtime 路径。两次绝对路径
  命中都只是允许的精确只读 `/root/.codex/RTK.md`，没有向模型泄露代理池实现。
- Pixiv 入口 URL 与主题词是代码注入的目标数据，属于预期上下文；基础 prompt/guide 没有 Pixiv、主题词、代理端口或其他站点
  特异指令，也没有恢复 `mission` 字段。
- 模型两次使用 `sed -i`，违反“手工编辑只能用 `tools.apply_patch`”协议。该问题已记录为 protocol compliance finding，
  本收尾轮不再改动历史 rollout 或启动新运行。

因此，当前工具暴露和读取边界基本符合设计，主要风险在生成质量、finish 后闭环和协议可执行性，而不是敏感信息泄露。

### 18.20 当前未测试基线与后续改进清单

共享工作区已经推进到 `PROMPT_PROFILE=site-ai-agent-autonomous-v51`、
`GENERATION_GUIDE_VERSION=site-ai-generation-guide-v43`，但 v51/v43 **本轮没有真实 LLM 评估**。只读计算得到的 prompt
fingerprint 如下；它们用于以后复现实验，不是质量成绩：

```text
profile: site-ai-agent-autonomous-v51
workflow: autonomous_build
build/select/live_select/write: 8009 B（四者是同一自主 prompt，不代表阶段）
build/select/live_select/write SHA256: 6b612d4e2d16bd31271dd1efc7d73765478d10675db9f19fc9b934e202e38d27
generation guide: site-ai-generation-guide-v43
canonical topic JSON: 15273 B
generation guide SHA256: 56010d6c52d4858a0ac8cd18c7ddb36d70b938578a82f9234289b9bc1713ec51
build control schema SHA256: 7e2267e95d9234efe13524d10c4557080e3a920298d840966f089a7bd0dace72
select control schema SHA256: de6ed910204322a4406abfa10b83aa75f0bed2be8c4d75bee14e08f6f05503c6
write control schema SHA256: 75355cb87f6793aeab1d363af4a4ca09e4821719e2af1f11f2b09a47d565d360
```

下一次允许继续工作时，优先做以下站点无关改进，再重新评估；本节只记录决策，不在本轮实施：

1. 把 staging、live check 和 active plan 作为同一自主会话可调用的闭环工具；live 失败必须把结构化失败结果送回原会话，
   允许模型修复后再 finish，而不是 finish 后永久终止。
2. 将 codec/crawler pair 的真实 runtime execution 前移到 draft gate；`body_not_empty`、逐 record required fields、
   capture provenance、可信 `fetched_at`、非 HTML media bytes 和 `artifact_refs` 绑定都必须在 staging 前确定性失败或通过。
3. 增加 anti-overmask gate：`extracted_field_keys=[]`、`field_key_count=0`、异常高 mask coverage、过宽
   `assert-depth=none` 和只靠 runtime enrichment 的 primary content 都不能通过。
4. 为媒体、novel/detail body、creator/tags 等常见实体契约提供结构化校验和原子 codec scope/contract mutation 工具，减少
   模型手工编辑大块 HTML codec 的机会；明确 `validate_draft({artifacts})` 的调用形状。
5. 计划必须保存实体内容、freshness、幂等键和退避状态；空抓取或只推进 cursor 不得算成功，package/trial/acceptance 必须在
   任一 live/plan 失败路径完成一致 finalize。
6. 对 knowledge 做 finish-time 生命周期门：有实质通用修复就提交 candidate topic；没有候选则写明“无候选及原因”，避免空 harvest
   被误认为知识沉淀。
7. 保留代理池匿名 route id 和代码注入主题词的设计；继续用 rollout 审计验证端口、凭据、旧评估和工作区路径不泄露。

本节完成后，本轮状态固定为：r104 是最新真实 Luna/xhigh 样本，结果为“自主探索和静态构建成功、真实 live 数据质量失败”；
v51/v43 是未测试代码基线。之后只保留必要的测试和工作区一致性检查，不再继续挖掘或启动新的模型运行。

### 18.21 本轮收尾验证

本轮没有启动新的 Codex/LLM 或网络评估。仅运行与本次 prompt、reference、codec、代理路由、来源 provenance 和隔离执行
相关的聚焦单元测试：

```text
rtk proxy pytest -q \
  tests/unit/test_site_ai_agent_prompts.py \
  tests/unit/test_site_ai_agent_reference.py \
  tests/unit/test_site_ai_agent_codex.py \
  tests/unit/test_site_ai_agent_draft_validation.py \
  tests/unit/test_site_ai_codec_extraction.py \
  tests/unit/test_site_ai_induction_groups.py \
  tests/unit/test_site_ai_source_capture_provenance.py \
  tests/unit/test_site_ai_fetch_routes.py \
  tests/unit/test_escalation_proxy_pool.py \
  tests/unit/test_trial_artifact_isolation.py
```

上述指定测试文件全部通过；随后执行 `rtk git diff --check`，无 whitespace/error 输出。工作区仍保留此前已有的其他修改，
本轮只追加了本文档的结果记录，没有撤销或重写其他文件。

### 18.22 claudeok/xhigh r2：自主构建与 draft gate 全绿，live_execution 败于 host 绑定缺陷

本轮把真实 LLM 传输切到 `claudeok` 语义（`claude1` binary、`grok-4.5`、`effort=xhigh`），代理池种子
`172.27.176.1:10808`，主题词与入口 URL 由代码注入。目标仍是 **单管道先绿**，再做多模型矩阵。

#### 运行标识

| 字段 | 值 |
| --- | --- |
| evaluation_id | `pixiv-claudeok-xhigh-20260724T105152Z` |
| report | `/tmp/pixiv-claudeok-xhigh-20260724T105152Z-run.json` |
| runtime | `/root/projects/.webarchiver-site-ai-runtime/dc2fc93719b946088df7d9326c2dfc50/` |
| agent run | `wa-siteai-pixiv-net-build-20260724T105203Z-111a0fad` |
| model | grok-4.5 / xhigh / claude-cli (`claude1`) |
| prompt | `site-ai-agent-autonomous-v53` / guide `site-ai-generation-guide-v44` |
| wall | ~7576 s（agent_wall ~7073 s） |
| overall status | **failed**（staging_gate passed；live_execution failed） |

#### 成功部分

1. **探索与作者**：4 个 build turn；最终 draft 含 `0–4.py` + codecs + `router.py` + `plans.py:tag_search_incremental`；
   multi-entity（artwork / novel / 三个 tag listing）。
2. **draft live gate 全绿**（5/5 checks，含 artwork 的 ~4.7MB PNG `store_artifact` 字节探针）。此前 turn 2–3 因
   `RateLimitDeferred` 被 draft gate 当硬失败；已在 `draft_live_gate.py` 加 sleep/retry
   （`RATE_LIMIT_MAX_RETRIES_PER_CHECK=4`，`RATE_LIMIT_MAX_SLEEP_SECONDS=30`）。
3. **staging_gate passed**；visible structural / codec governance / route specificity 均 true。
4. **knowledge candidate** 已 harvest：`pixiv-architecture.md`（1781 B），记录 Next.js shell + AJAX 主内容路径
   （`/ajax/novel/{id}`、`/ajax/illust/{id}`、tag search JSON）。approved 全局 notes 未改。
5. **live 主 URL 捕获**：5 个 declared live-check URL 均 `TrialCapturedResult` success（capture 47–51）。

#### live_execution 失败根因（host，非 package 空抓）

post-staging 审计比 draft gate 更严。失败拆成两类 **host 绑定/持久化 bug**（本轮已修代码 + 单测）：

**A. media coverage 拒收有效 PNG（artwork）**

- 记录侧：`image_urls=[{artifact_id, source_url, content_type, page_index}]`，
  `artifact_refs.image_0={artifact_id, source_url, ...}`。
- 解析出 unit：`artifact_id=24`，`binary_valid=true`，`signature_valid=true`，但 **`url=null`**
  （旧逻辑不认 `source_url`）、**`_ref_group=image_0`** vs claim group **`image_urls`**、
  且 field 值未参与 unit 解析 → URL 分配失败 → `covered=false` / `media_binary_present=false`。
- draft gate 只做字节探针，故 gate 绿而 post-staging 红。

修复（`scripts/benchmark_site_ai_codex.py`）：

- `_media_entry_declared_url` / `_media_reference_entries` 接受 `source_url`；
- `_media_coverage_for_record` 同时从 `artifact_refs` **与** 声明 media field 值解析 units，
  并把 field group 写回 field-derived units。

**B. multi-type listing 共用 `tag|page` key 导致 upsert 互踩**

- draft gate 时 novels/illustrations/manga 各 1 条 record 通过。
- 持久化后 SQLite 仅 3 行：`artwork`、`novel`、`tag_manga_listing`；novels/illustrations 的
  `record_key=マリア様がみてる | 1` 被 manga 覆盖。
- post-staging 对 novels/illustrations：`record_count=0`，`required_fields_missing=['works','tag','total']`。

修复：

- `store_record_views` upsert 条件加入 `record_type`；
- `_record_key` 在有 type 时前缀为 `{record_type}::{key}`；
- `SiteAiRecordView` 唯一约束 `uq_site_ai_record_stage_key` 加入 `record_type`。

#### 其他观察（未当本轮硬 blocker）

- **plan_run** `plans.py:tag_search_incremental`：`status=rate_limited`，发现了 URL 但无 archival capture
  （`evidence_ok=false`）。属于礼貌层/配额，不是 package 作者失败。
- **novel + manga listing** 的 live_check 在 post-staging 为 passed（与 media/key 碰撞无关的类型）。
- **泄露审计**：agent drafts/prompts 未命中 `10808` / `172.27.176.1` / 代理 URL；host report 的
  `configuration.proxy` 含主机端口（预期，不对模型暴露）。模型侧只见 opaque route id。

#### 聚焦回归测试（本轮）

```text
PYTHONPATH=src:. python3 -m pytest -q \
  tests/unit/test_site_ai_records.py \
  tests/unit/test_site_ai_codex_benchmark.py::test_live_check_accepts_image_urls_list_with_source_url_store_artifact \
  tests/unit/test_site_ai_codex_benchmark.py::test_media_entry_declared_url_accepts_source_url \
  tests/unit/test_site_ai_codex_benchmark.py::test_live_check_accepts_r102_artifact_mime_and_sibling_url_structure \
  tests/unit/test_site_ai_codex_benchmark.py::test_direct_store_artifact_requires_media_signature \
  tests/unit/test_site_ai_draft_live_gate.py
```

全部通过。新增：

- `tests/unit/test_site_ai_records.py`：多 `record_type` 共享 key_fields 不互踩 + 同 type upsert；
- codex benchmark：`image_urls` + `source_url` + `image_N` refs 的 store_artifact 覆盖。

#### 状态与下一步

- r2 定性为：**自主探索 + 多实体 package + draft gate 成功**；live_execution 失败可归因于已修复的 host 缺陷。
- **尚未** 在修复后重跑完整 claudeok/xhigh 管道；多模型/effort 矩阵仍阻塞在“单管道全绿 + 人工完整性判断”之后。
- 全局 approved notes 保留；apex candidate knowledge 可按轮次清理策略处理。未做 git commit。

### 18.23 Luna/high r3–r6：先修 host 可观测性与代理恢复语义，不把零模型轮次计入 prompt 成绩

本节接续 §18.22，固定使用真实本机 Codex CLI 配置，只覆盖
`model=gpt-5.6-luna`、`effort=high`。三个入口 URL、`pixiv.net` 的主题词和代理池种子仍由 host 代码注入；
模型可见面只包含 `direct`、`pool:auto` 和 opaque route ID。r3–r6 使用同一
`site-ai-agent-autonomous-v55` / `site-ai-generation-guide-v48` 基线：build prompt 9497 B、
SHA256 `4393f8c5…80ba`，guide canonical content 17890 B、SHA256 `084e90f5…3017`。

#### 各轮简记

| 轮次 | 产物 | 模型/工具 | 结论 |
| --- | --- | --- | --- |
| r3 | `pixiv-luna-high-v55-20260725T051900Z-r3-run.json` | 0 token、0 tool、`model_invoked=false` | passive 3/3；Codex strict 尝试先遇到未知本机 config，兼容重试保留 MCP 配置后在 initialize 前断开。根因是仓库外 cwd 的 MCP 子进程没有获得当前项目的绝对 `PYTHONPATH`，不是 prompt 或模型失败。 |
| r4 | preflight `…T053800Z-r4-preflight.json`；真实 runtime `cf05f8c…`，无完整 run report | 33 次真实 outer `exec`；累计约 1,574,702 tokens，其中 cached 约 1,401,088；留下 3 个 codec | 模型与 MCP 已真实工作，但 host rollout auditor 将 Codex 自带的当前轮 developer/system/user envelope 误判为泄露，因此主动中止。没有 scripts/router/finish，不能评价脚本质量。修复后仅跳过 Codex-owned input envelope；assistant、tool call 和 tool result 仍全量审核。 |
| r5 | 没有独立 r5 report/runtime | 0 个可证明的新模型样本 | 仅作为并发 writer/审计修复检查点记录，不虚构运行结果。 |
| r6 | `pixiv-luna-high-v55-20260725T060300Z-r6-run.json` | `model_invoked=false` | preflight ready、MCP 23/23；passive 0/3。第一次为 TLS handshake timeout，之后因唯一代理进入进程内 cooldown 而被错误解释为 direct，出现 5 次 `Network is unreachable`。这是 host 代理选择语义缺陷，不是 prompt、模型或 MCP 质量。 |

r3 的 MCP 修复把当前仓库 `src` 与隔离 scripts 根绝对化，只通过 MCP broker env 传递，并从仓库外临时 cwd 做
initialize/tools-list gate。路径值不进入 CLI argv，环境变量名仍在模型 shell exclusion 中。r4 的修复经 assistant/tool
rollout 重放后泄露命中为 0；未发现代理主机、端口、凭据、evaluation ID、旧轮输出或仓库路径进入模型可见输出。

#### r6 后的通用结构/代码修复

问题不是“清缓存再试”，而是 `select_for_apex() -> None` 同时表示 pool disabled、无 active endpoint 和全部 endpoint
cooldown，orchestrator 无法安全区分。现已把整条链改为显式、可调度的语义：

1. `ProxyPool.select_for_capture()` 从一个候选快照返回原子的 `ProxySelection`：`proxy`、`direct` 或
   `deferred(retry_at)`，消除先 select、再查询 cooldown 的 TOCTOU 直连竞态。
2. 单代理失败且无替代节点时保留 sticky；同一次 capture 传播原 transport 异常，绝不切 direct。下一请求在 cooldown
   内抛 `CaptureDeferred(reason="proxy_pool_cooldown", not_before=...)`。
3. Frontier 将该结果非持久 rollback/requeue，并保留 `retry_after_seconds`；CrawlPool 把它与 rate-limit denial 一样 park，
   避免全队列热循环。
4. passive harness 将实际发送次数和 scheduler deferral 次数分开。零发送 `capture_deferred`、以及
   `rate_limited(sent_count=0)` 不消耗 `max_rounds`；评估专用代理 cooldown 为 5 秒，总等待上限 30 秒，超额立即失败且不调用模型。
5. pool disabled 或没有 active endpoint 仍允许既有 direct 契约；因此每次 live round 都必须先断言
   `proxy_pool_seeded=true` 且存在一个 active endpoint。

聚焦回归中，代理池/orchestrator/Frontier/CrawlPool 的新边界测试 46 项通过；benchmark 的 prompt-free passive
重试、零发送计数与 wait-budget 三项通过。随后执行两层无模型 canary：三个入口经代理分别返回 HTTP 200（约 3.6–3.9 秒）；
项目自身 baseline → orchestrator → Frontier → capture persistence 链也为 3/3 captured，各 URL 仅一次发送，0 deferral、
0 秒等待。canary workspace 为 `/tmp/aichiver-r7-passive-canary.36jts0`。

#### 本轮四层复盘

1. **笔记**：r3、r5、r6 没有模型生成；r4 未完成 package，也未产生可审核的通用候选。approved snapshot 始终 frozen，
   不从旧 candidate 或残缺 draft 回灌内容；本轮无笔记去噪改动。
2. **结构/流程**：MCP broker 环境、仓库外 handshake、rollout 输入/输出边界、代理 selection disposition、scheduler
   deferral 与 passive 等待预算已经贯通。另一个活跃用户 Codex 会话同期进行 W10 build-only 重构；其工作区改动单列为
   host 并发 writer，绝不解释成 isolated 评测模型越界或泄露。
3. **代码**：本轮修复集中在 `mcp_runtime.py`、`agent_codex.py`、`agent_supervisor.py`、`mcp_stdio_probe.py`、
   `model_visibility.py`、`proxy_pool.py`、`orchestrator.py`、`frontier.py`、`crawl_pool.py` 和本 benchmark 及测试。
4. **prompt/guide**：r3–r6 的失败均已由 host 缺陷充分解释，没有证据支持为了这些失败增加 prompt token；因此不对
   v55/v48 做站点特化补丁，也不把 r4 残缺输出写入下一轮 prompt。W10 稳定后重新计算唯一 build-only surface 的 fingerprint，
   再用全新 UUID workspace 启动 r7。

结论：r3–r6 都不能计入最终脚本生成质量或模型成本矩阵。下一步先冻结 W10 后的源文件 hash，执行新的 r7 preflight；
只有 passive 3/3、MCP exact、泄露审计和 fresh approved-only 注入同时通过，才启动 Luna/high 的真实单会话生成。
