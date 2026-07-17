# Site-AI Codex 真实生成评测与 Prompt 改进记录

最后更新：2026-07-17

当前运行时冻结版本是 `site-ai-agent-progressive-v24` + `site-ai-generation-guide-v22`。static select/write
分别为 `1163/2195` chars；生产真实 LLM 仍只允许本机 Codex CLI，模型按 Luna -> Terra -> Sol 独立 fresh
fallback，reasoning 固定 `high`，本轮网络代理为 `http://127.0.0.1:20171`，且从未使用第二个 LLM judge。

最新完整成功的真实生成闭环是 synthetic r37（Prompt v23/Guide v21）：一次 supervisor induction、零 LLM
induction、零 validation revision，visible/holdout assert 与 byte-exact round-trip 全部通过并进入 staging。随后
BeachAudio r38 真正进入了复杂 codec authoring/repair，但第一次 LLM patch 在三个 JavaScript 字符串结束引号前
多写反斜杠；旧 validation 只把它概括为 fixed-point failure。v24/v22 已把该类失败改成带 capture ID、URL、
expected/observed 的 bounded `repair_targets`，并把每次 repair 改为无 MCP 的 fresh session。r39--r45 的后续
失败均发生在 provider/tool-use 层：确定性 bootstrap 已完成一次 induction，但模型没有完成 crawler/router
authoring；r43--r45 已被新机制准确归类为 `author stall`，不能算作模板准确率失败。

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

Codex 直接看到 `list_tools`、`describe_tool`、`call_tool` 三个 meta tools；底层 Site-AI 工具按 phase
双重限制，既不能从目录发现，也不能直接绕过 executor：

- select：只开放 count、URL、capture/artifact summary、notes 等 evidence 工具；guide 只允许
  `mission/evidence`；禁止 induction、authoring 和 bulk HTML；
- write：开放完整 authoring 工具；
- repair（当前 v24）：MCP 定义、tool allowlist 和 guide allowlist 全部为空；只能按程序给出的 bounded
  `repair_targets` 修改已有文件，再由 supervisor 做完整确定性验证。历史 v9 的 repair 工具面仅用于解释旧报告，
  不再代表当前代码。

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

## 15. 当前 Prompt v24 / Guide v22 与代码流程

本节取代 §3.2--§4 中带“当前”措辞的旧 v9 描述；旧节仍用于解释 r1--r24。冻结源码为
`src/webarchiver/site_ai/agent_prompts.py` 与 `src/webarchiver/site_ai/generation_guide.py`。

| 内容 | chars | SHA-256 |
| --- | ---: | --- |
| static select | 1163 | `2996e4922b7f63b3c0f06350994286ca9ea2ae95058b95f028162cb7d2c66c66` |
| static write | 2195 | `962e50c4bf01c6f265a9cca1e26e5ff122fad1dca82b10e92840d365ecbd8b0d` |
| static 合计 | 3358 | 两阶段分开发送，不在同一 turn 重复 |
| Guide v22 content | 按 topic 披露 | `95848b50cfcf39b656216d38cf7914fefa3f5b244152b656cf5e86200ff70f0e` |

### 15.1 最小常驻意图与渐进式披露

v24 常驻文本只保留不能交给工具输出临时解释的约束：stored evidence 是输入、运行时代码确定性且不得调用 LLM、
最大化观测页 shared literal、字段/文本/属性值差异只能是 var、singleton 不是 arm、只有重复且不兼容的 DOM
结构允许 oneof、future drift 以后修。select 只消费 supervisor 已附的 bounded evidence；没有 handoff 时才调用一次
`inspect_select_evidence`。write 明确 supervisor 已完成一次 pre-induction/batch validation，模型不得 re-induce，
只处理命名的 markup/semantic/equality targets，并用一个 patch 完成标准 crawler/router fast path。

语法、crawler scaffold、route 细节、codec/profile/relation/finish 规则仍放在 Guide topic。supervisor bootstrap 会把
最多两个 generic rich semantic targets 及 focused evidence 直接附给 author，避免模型先 profile 全局再决定看哪里。
这不是减少 hard gate：最终 fixed point、governance、stored-address uniqueness、semantic review、exact equality、
visible assert 与 byte-exact round-trip 全由程序重新计算。

### 15.2 统一 structured repair targets

draft validation 不再让某个 codec 的 text fixed-point failure 全局阻断 historical validation；同轮继续聚合每个 codec
的历史 assert/round-trip、shared-markup、semantic、equality 和 address 证据。统一 target 只有五类：

- `historical_drift`：`codec/field/drift_kind/reason/expected/observed/samples`，sample 带 index、capture ID、URL；
- `lift_shared_markup`：只给 named field、common tags、shape/profile counts 和 bounded focused evidence；
- `identity_derive`：精确 `source -> field`；
- `resolve_generic_field`：精确 generic field 及相邻 literal/values/markup evidence；
- `unique_record_addresses`：完整 bounded address 列表及总数。

repair prompt 只序列化这些 targets，不再复制整份 validation report 或旧 session 历史。每次 repair 都是 fresh
Codex session，MCP 工具面为空；允许的动作仅为文件 patch 和 unchanged artifact declaration 的 `finish`，之后由
supervisor 做全量验证。每次失败还会持久化 `validation-attempt-N.json`，因此失败证据可审计且不会因下一次 provider
turn 覆盖而丢失。

historical drift 的 reporting 层会为缺少 `observed` 的 anchor 尝试精确、局部的一字符引号/反斜杠变体；它只用于
生成 repair evidence，不进入 `assert_extract` 热路径，也不根据 partial extraction 推断新的 semantic/equality。
原 fail-fast round-trip API、status 与错误文案保持不变；新增 observation API 才逐样本返回完整结构化结果。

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

### 15.4 当前仍未关闭的 prompt/repair 精度项

static `1163/2195` chars 只衡量常驻文本，不能代表实际发送量。r43 的四个真实 prompt 分别为 select `2413`、
author `9441`、restart `9908`、stall retry `9841` chars，合计 `31,603` chars；完整 bootstrap/guide 在 fresh retry
中重复，说明 v24 已压缩 invariant prompt，但动态 author brief 还没有达到“最少 token”。下一步应把完整审计
manifest 与 LLM brief 分离：零 target 只传 URL、codec path/hash、target counts 和 validation passed；非零路径只传
具体 target evidence；retry 复用同一 compact brief，并增加 actual prompt bytes/重复率/amplification gate。

structured target 也有明确 bounded 边界：单个 expected/observed 当前最多 160 chars，统一 targets 最多 128 个，
其余只计入 `repair_targets_omitted`。这对 r38 的三个短 anchor 足够精确，但不能把所有长 anchor/大批量 collision
都称为“完整 evidence”。当前 repair prompt 仍写 `Evidence is complete`，却没有把 value truncation/omitted 状态交给
模型。应增加 value SHA + codec offset/span + truncated 标志，并在 omitted=0 且值完整时才使用 complete；否则
fail closed 后确定性分页，或提供只读、严格 bounded 的 codec-span 工具。需要新增长 anchor 与 >128 targets 回归。

preflight 目前验证进程内 MCP definition/schema，尚未做不经 LLM 的真实 stdio `initialize + tools/list` smoke；所以
r43--r45 只能证明 provider 没有调用工具，不能完全区分 provider policy 与 stdio surface。Luna -> Terra -> Sol 也仍
由三次人工显式 fresh benchmark 组成，尚无统一 outer manifest/runner。两项都不得通过在单 run 内自动换模解决。

## 16. r25--r45 真实 Codex 改进历史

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

## 17. 当前确定性复测与证据索引

Prompt/repair 改动后，完整 `site_ai_* + template_tree_* + codec_* + runtime_safety` 相关回归约 917 项全部通过；
`compileall` 与 `git diff --check` 通过。新增回归明确覆盖：非 canonical codec 同轮仍报告 historical drift、
expected/observed/capture ID target、fresh repair、repair 零 MCP、validation attempt 持久化、write-stall retry 和
bootstrap semantic target 预计算。

同一代码的 deterministic 数据集报告为
`.artifacts/codec-benchmark/report-maximal-k2-post-v24-v12.json`：四站 SWDE + 4 Dragnet cases，status `ok`，
elapsed `601.33s`，`uses_real_llm=false`；SWDE induction self-consistency/fixed-point/semantic fixed-point/governance
均 1.0，Dragnet evidence content recall/noise-free completeness/round-trip 均 1.0。最新专用 induction timing 为
`.artifacts/codec-benchmark/report-induction-post-v24-k2-k5-k10-v10.json`，详见 dataset 文档 §14。

r25--r45 主报告按文件名保存在 `.artifacts/site-ai-codex-eval/`；其中应优先审计：

- r33 supervisor bootstrap：`synthetic-terra-v18-guide-v17-r33-supervisor-write.json`；
- r34--r37 A/B：`synthetic-luna-v20-guide-v18-r34-real.json` 到
  `synthetic-luna-v23-guide-v21-r37-balanced-route-fastpath.json`；
- r38 root cause：`swde-beachaudio-luna-v23-guide-v21-r38-balanced-route-fastpath.json` 及对应 run-dir draft/audit；
- r42 validation attempt：`synthetic-luna-v24-guide-v22-r42-repair-targets.json`；
- r43--r45 author stall：`synthetic-luna-v24-guide-v22-r43-author-stall-retry.json`、
  `synthetic-terra-v24-guide-v22-r44-author-stall-fallback.json`、
  `synthetic-sol-v24-guide-v22-r45-author-stall-fallback.json`。

post-v24 顺序报告为 `.artifacts/codec-benchmark/order-invariance-post-v24-k2-k5-k10.json`：12/12 site-k rows
codec sequence byte/SHA exact equality，36/36 named order runs 通过全部 hard gates，204/204 页面 zero drift +
byte-exact round-trip；字段/hole/form signature 因完整 serialized codec bytes 相同而完全一致。精确 distinct-order
分母、报告 SHA 和成本见 dataset 文档 §14.5。
