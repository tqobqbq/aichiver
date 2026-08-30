# 主线三：真实 LLM 生成 Site-AI Package 实验计划

> 状态：**当前实验执行入口**，不是package/runtime的上位产品合同。
> 最近决定：2026-08-31 JST。
> 上位约束：`requirements-and-framework.md`、`architecture.md`、`site-ai-package-runtime-contract.md`、`script-authoring.md`。
> 原2000余行候选架构、逐轮日志和废弃checklist已压缩；完整旧正文从Git history读取。

主线三验证：在没有站点特异答案和前轮结果污染的条件下，真实Generator LLM能否使用生产等价数据、工具和Site-AI合同，
为网站生成小而完整、可验证、可维护的确定性package。实验可以推动通用Prompt、工具和Host改进，但任何单站evaluator都不是
正式产品的开放式语义审核器。

## 1. 权威、角色与边界

- **Owner**：用户最新明确指示最高优先，可覆盖任何实验默认、笔记或结论。
- **实验对话控制LLM**：与Owner对话、规划变量、核对证据、分类失败和维护共享实验笔记。它不充当第二个Generator，也不能把
  推测写成已取得事实。
- **Generator LLM**：被测模型，只负责本轮target决定、证据探索、candidate编写和同session validation repair。
- **Host**：提供direct capabilities、无副作用candidate checker、Git commit/export、静态contract、
  `prepare -> trial -> rollback`、严格终态和资源结算。
- **人工package review**：决定是否Accept一个exact candidate commit；它与实验笔记治理是两个独立动作。
- **站点evaluator**：只在单个实验内提供确定性质量信号；其URL、字段、oracle和答案不得进入下一轮Prompt、共享笔记或正式runtime。

package/runtime、事务、发布与安全语义始终以上位合同为准。本文件只拥有实验变量、运行顺序、评价口径、轮次记录和实验笔记治理。

## 2. 固定实验原则

1. **生产等价能力优先**：Generator获得正式项目数据库应用DSN与完整SQL、原packfile、focused current source/SDK/docs、
   普通candidate、shell/Python、direct network、Web Search和显式Authoring proxy route。不得用SELECT-only、Apex scope、
   round-local clone、旧MCP/tool broker或JSON/base64 Artifact投影代替。
2. **SQL effect真实**：DDL/DML可在package review/activation前永久提交；Reject、validation rollback或package delete不会自动撤销。
3. **Clean room只防评测污染**：不得暴露前轮candidate、模型输出、评价报告、失败分析、实验目录、站点答案或因前轮结果形成的
   补丁说明。当前正式通用源码、文档、工具和已纳入baseline的通用改进可以正常可见。
4. **初始URL只是普通观察**：已有URL/Capture不声明完整站点范围、入口族或逐项coverage义务。模型应抽样page/API/search/
   pagination/detail/异常变体，再建立可证伪的数据模型假设。
5. **尽早形成纵向切片**：先完成route、lifecycle、一个真实extraction/storage路径并运行checker；只为具体语义或validation缺口
   扩大阅读和实现，不先穷举全仓库。
6. **运行时代码确定性**：生成的package在线运行时不得调用LLM。entity、identity、relation、version、pagination、media、
   periodic和storage必须从证据推导。
7. **最小但完整**：不增加无consumer periodic/frontend、compatibility layer、通用abstraction、重复payload或廉价可重建cache。
8. **基础设施失败与模型质量分开**：provider、网络、权限、进程、cleanup、数据库、validator和evaluator故障不得记为candidate语义失败。
9. **严格Hash禁令**：Prompt、工具响应、round label、报告、模型比较和笔记不得为便利或“看起来可校验”新增hash/digest/fingerprint。
   使用模型名、effort、round名、原始结构化字段、exact bytes和已有Git/DB identity。
10. **Prompt准确而不替模型编排**：只固定真实目标、能力、合同和安全边界；不设置没有平台依据的工具顺序、阅读配额或人为fetch门。

## 3. 模型与 effort 实验矩阵

当前实验只比较：

| 模型 | effort |
|---|---|
| `gpt-5.6-luna` | `xhigh`、`max` |
| `gpt-5.6-terra` | `xhigh`、`max`、`ultra` |

- Luna不使用`ultra`。
- 首个稳定基线从**Luna / max**开始。
- 优先使用足够完成任务的更小、更快组合；只有证据表明输出质量受模型或effort限制时才升级。
- 当前处于实验阶段，**没有产品级默认组合**。实验完成、项目正式上线前，再根据质量、稳定性、时延和成本选择默认与fallback。
- 代码中的Luna/xhigh临时默认和`Sol` allowlist不是产品决定，也不属于当前比较矩阵。
- 同一generation conversation内不得悄悄切换模型/effort；切换必须启动新的、可区分round。

## 4. 渐进式披露与直接能力

Generator首先读取`site-ai-authoring-quickstart.md`，再按问题读取：

- `script-authoring.md`：package、context、storage、archive、periodic和frontend；
- `site-ai-package-runtime-contract.md`：精确operation/recovery边界；
- `src/aichiver_site_package_sdk/`与`src/site_package_sdk/`：public types/signatures；
- 明确暴露的Package 0 source；
- 通过`rg`定位的`src/aichiver/site_ai/`窄实现符号。

直接环境至少包括：

```text
AICHIVER_DATABASE_URL
DATABASE_URL
AICHIVER_ARTIFACT_PACKFILE_ROOT
AICHIVER_CANDIDATE_ROOT
AICHIVER_SOURCE_PATHS_JSON
AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL
AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL
AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON
AICHIVER_GLOBAL_NOTES_PATH
```

规则：

- `psql --dbname "$DATABASE_URL"`使用同一正式应用数据库；
- 先用SQL查Artifact/Capture locator，再用普通程序读取packfile精确区间；
- 网络命令默认direct。需要其他出口时先运行
  `python3 "$AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL" list`，再显式选择route；provider transport不自动进入模型shell；
- 每次结构性修改后运行`python3 "$AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"`；它只做无副作用static contract检查；
- Host最终仍对exact Git commit export独立执行完整validation，模型自检不能替代完成门；
- candidate预置忽略`__pycache__/`与`*.py[cod]`，direct环境设置`PYTHONDONTWRITEBYTECODE=1`，最终contract仍拒绝bytecode cache；
- Codex JSON事件只进入host-only audit；报告可汇总event/item类型、数量、失败计数和bytes，不复制思考文本、命令参数、session ID或站点数据。

## 5. 实验笔记治理

共享baseline为`scripts/site_packages/knowledge/global-notes.md`；每轮Generator只编辑round-local普通文件`GLOBAL_NOTES.md`。
笔记只保存可跨站或宽泛站点类型复用、且尚未由Prompt/quickstart/正式文档表达的经验。

流程：

1. fresh round从当前共享baseline创建round-local文件，不读取前轮未采纳文本；
2. Generator可以重写、合并、删除或提出通用经验；它的编辑不是自动跨轮记忆；
3. round结束后，**实验对话控制LLM**依据本文件原则、完整过程和当前证据检查差异；
4. 符合原则且确有新增价值时，控制LLM直接修改共享baseline；不符合时删除、改写或拒绝；
5. 当前实验**不经过人工笔记审核、knowledge proposal promotion、内容digest复核或package Accept联动**；Owner仍可覆盖判断；
6. 下一轮只看到控制LLM已写入的共享baseline；Generator原始notes、评价报告和对话不自动继承；
7. `GLOBAL_NOTES.md`永远排除在candidate Git source、package commit和runtime export之外。

笔记不得保存当前domain、URL、ID、selector、endpoint、字段答案、candidate code、result、cost、模型排名、失败叙事、站点evaluator规则
或装饰性hash。允许内容必须能脱离本轮坐标独立成立。

当前代码仍把round notes送入human-approved proposal/promotion；这是2026-08-31最新决定下的待执行代码债务，不能反向覆盖本节。

## 6. Candidate、验证与评价

Generator在普通writable candidate中工作，Git metadata对模型不可见。Host是唯一Git writer：

```text
candidate edits
→ side-effect-free candidate checker
→ strict terminal {action: submit|refuse, reason: ...}
→ host commit exact tree
→ static contract
→ prepare(ctx)
→ trial(ctx)
→ root ROLLBACK
→ optional experiment evaluator
→ same-session repair or terminal result
```

- candidate revision只使用Git commit OID；不建立`PackageTree`、candidate digest、bytes snapshot或永久attempt ref；
- validation feedback必须有界、站点中立，只描述candidate-owned且可操作的问题；
- evaluator/Host自身失败时停止并修基础设施，不要求Generator盲修；
- repair继续同一Generator session，保留未受影响的已证工作；
- 最终package必须通过正式static/dynamic validation；单站evaluator通过不能替代正式contract。

Pixiv-only实验可在人工Accept后继续做production activation、bounded live recapture/frontier和table/sample评价；该闭环只验证当前实验目标，
不成为通用上线流程中的第二个LLM或开放式semantic oracle。

## 7. 单轮执行顺序

1. **冻结输入**：目标、模型/effort、代码revision/dirty baseline、Prompt profile、工具版本、数据库/packfile基线和评价口径。
   使用exact file copy、Git status/diff和原始结构化配置确认过程中无变化，不新增内容摘要。
2. **Preflight**：证明provider、CLI、candidate、Git、完整SQL、packfile、direct/network/proxy route和进程结算可用；no-model结果不算质量证据。
3. **Fresh generation**：不给前轮candidate、答案或report；允许当前正式通用能力。
4. **Host validation**：区分provider、Host、candidate、evaluator四类failure owner。
5. **语义评价**：优先source-native identity、fact coverage、relation、version/delete recovery、pagination、正文/media、storage amplification和增量成本。
6. **Repair或停止**：只有有界、可归因candidate问题进入同session repair；重复问题或基础设施故障停止round。
7. **控制LLM复核**：整理原始指标、判断结论强度、维护共享notes并决定下一变量。
8. **清理与验证**：证明model process、cgroup、run root、temporary files和无意DB资源按合同结算；正式SQL已提交effect不伪装成rollback。

实验代码只放`local_experiments/`；已明确属于核心runtime的通用能力才进入`scripts/`与`src/aichiver/`。

## 8. 记录与比较口径

每轮至少记录可读原值：

- 模型、effort、Prompt profile、代码revision/dirty baseline和round名；
- 是否真正调用模型，Discovery/Authoring/Repair次数，elapsed time；
- provider报告的input/cache/output/reasoning token与tool-call数量；
- candidate文件数、Python文件数、源码bytes、表/index/constraint和Artifact使用；
- static、dynamic、evaluator状态与failure owner；
- source fact coverage、relation、update/delete recovery、pagination stop、正文/media、storage amplification与maintainability；
- cleanup和不可自动回滚的数据库effect。

只有目标、输入baseline、评价口径和基础设施相当时才比较。elapsed/token更低但语义不完整不算更优；高effort偶然成功也不能直接固化为产品默认。

## 9. 当前实现检查点

### Direct authoring 收敛

当前dirty working tree已具备或正在收口：

- 完整SQL、raw packfile、focused source、direct network和显式proxy route；
- quickstart与无副作用candidate checker；
- clean-room source选择、普通candidate、strict terminal JSON和same-session repair；
- prompt-before-provider持久化、provider transport与model shell分离；
- Git commit/export、static contract、rollback validation和notes不进入package source；
- Pixiv-only `reset → seed captures → real generation → static evaluator → human package Accept → activation → bounded live evaluation`实验闭环。

### 最新真实round

| Round | 结果 | 证据边界 |
|---|---|---|
| `luna-max-r01` | Codex子进程被`SIGTERM`中断，无candidate | 基础设施inconclusive，不计模型/Prompt质量 |
| `luna-max-r02` | 旧Prompt/旧audit下约69分钟首次写出约61KB candidate，主动建立user/work/tag/body/source/media/page/series/search等关系表，并包含detail、正文、media和periodic路径 | 正式输入在运行中变化且旧环境产生`__pycache__`；只证明探索落地过晚和效率问题，不进入模型排序 |

r02记录形成时仍在90分钟turn内运行；它结束后的任何新事实必须由控制LLM核对原始report后再写入本表，不能仅凭process存在或中间文件推断成功。

### 尚未完成

- notes代码尚未切换为控制LLM直接维护baseline；
- model policy尚未与Luna/Terra矩阵对齐；
- 最新direct/quickstart/checker路径尚无输入稳定的完整真实round；
- 至少一个合理结果为`none/skip`的目标尚无质量证据；
- Luna/Terra允许组合的数据不足以选择上线默认；
- 单站evaluator仍只能证明对应target；
- strict Hash禁令下的现有未批准用途另见`current-state-and-architecture-debt.md`。

## 10. 历史实验保留的通用结论

旧Pixiv/Luna轮次仅支持以下有限结论：

- 零自定义Site-AI MCP的数据面可行；模型能使用普通SQL、packfile、exec和network探索并写candidate；
- raw packfile直读可行，不需要base64或逐Artifact导出；
- 初始seed不进Prompt时，模型仍可把数据库观察当普通证据；
- Generator能自行发现detail/API/media并形成10～13表的关系化模型，Artifact可用于大型bytes；
- same-session validation repair能改善candidate，但Host误分类和evaluator偏差会制造无效repair；
- Git current/best比自定义PackageTree checkpoint更直接；
- 大型单文件、重复listing state、过度表设计和晚落地是主要效率/维护风险。

这些是设计信号，不是当前代码路径验收。旧round逐项elapsed、token、candidate、evaluator issue和基础设施故障从Git history读取。

## 11. 下一步与实验完成门

当前顺序：

1. 将notes治理、model矩阵与Prompt/代码对齐；
2. 等所有旧Generator进程结束，冻结正式输入并运行完整no-model preflight；
3. 从空数据库、空package state和唯一共享baseline启动Luna/max稳定round；
4. 独立审查candidate、Host分类、数据库effect、notes差异和cleanup；
5. 只针对已观察到的通用缺口改进Prompt/quickstart/tool；
6. 运行至少一个合理`none/skip`目标；
7. 在同等baseline比较Luna/Terra允许effort；
8. 删除落败实验实现和被取代compatibility；
9. 实验结束后才决定产品默认组合，并迁入正式配置/运维文档。

完成至少要求：

- 最新正式generation path真实调用模型并形成可评价candidate；
- static、`prepare -> trial -> rollback`、same-session repair、Git revision、human package review/activation和current execution有可追溯证据；
- 完整SQL、packfile、direct/proxy network、candidate checker与严格终态均真实使用；
- clean-room审计未暴露前轮答案，notes只含控制LLM复核后的通用原则；
- Generator对至少一个target正确选择不生成；
- model/effort比较口径一致，足以给出上线默认和fallback政策；
- 基础设施失败不计模型质量，所有未取得证据的门明确标记未完成。

### 10.31 2026-08-31：冻结基线后的真实 Pixiv 结果与模型比较

本节由冻结 revision 上的串行 gated benchmark 生成。每轮都从空数据库、空 package state 与唯一人工批准笔记开始；新轮次未读取任何前轮 candidate、输出或站点答案。初始 URL 继续仅按 10.21 作为普通观察。

完整 production flow（静态合格、显式 Accept、publication/activation、真实重抓、live evaluator）可用：**False**。

| Rank | Round | Model | Effort | Static | Live | Generation seconds | Tokens |
|---:|---|---|---|---:|---:|---:|---:|
| 1 | `terra-max-r01` | `gpt-5.6-terra` | `max` | — | — | — | — |
| 2 | `terra-ultra-r01` | `gpt-5.6-terra` | `ultra` | — | — | — | — |

所有 `GLOBAL_NOTES.md` 仍是待人工审查的 round-local 提案；benchmark 未自动 promotion。候选笔记另存为 review packet，只有去除当前域名、URL、字段答案、代码、结果、成本和轮次叙事，并确认跨站或宽泛站点类型可复用后，才能显式替换批准基线。

详细静态/live 非通过项、candidate 行数、provider 事件形状和生成指标见 `local_experiments/site_ai/pixiv/rounds/` 与生成的 benchmark JSON/Markdown。
