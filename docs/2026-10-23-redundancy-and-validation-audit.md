# Aichiver 代码与流程精简审查

审查日期：2026-10-23。基线是当前工作树，包含已有未提交修改与新实验工具。初次审查只新增报告；下文发现与行号记录的是实施前基线。用户随后授权实施第 4–18 项、低优先级清理及 Artifact 补救移除，实施记录见文末。第 1–3 项及其他待取舍方案不在本轮范围。

目前最值得清理的是旧流程留下的扩展接口、内部数据的重复验证、已经失去决策作用的配置通路，以及实验控制器中的跨轮继承和重复配置覆盖。核心的归档、Frontier、Learning、Template Tree、站点脚本生成与发布均有现行需求依据，不能按代码量或暂时禁用判断为多余功能。

**项目目的与代码结构**

Aichiver 是可生成站点应用的网页归档平台。站点 package 负责抓取、解析、发现、业务表、归档、render、periodic 与可选 frontend；平台负责永久身份、存储、调度、共享资源、执行结算和发布事实。

| 代码范围 | 目的及主要调用关系 |
|---|---|
| `src/aichiver/api`、`cli`、`application`、`frontend` | 运维界面与在线操作；CLI 经 HTTP 复用 serve 的资源 |
| `app.py`、`crawl/coordinator.py`、`crawl/frontier`、`crawl/periodic` | 单进程资源组装、唯一 coordinator、单队列扫描与定时调度 |
| `packages`、`site_package_sdk` | 每 package 常驻 Cell、RPC、调用事务、默认 hooks 和通用解析能力 |
| `archive`、`capture`、`db` | Capture/Artifact、限速、身份与数据库事实；离线 replay 只读保存内容 |
| `authoring`、`packages/source` | LLM 生成与修复、Git candidate、exact commit 验证、审核与 activation |
| `crawl/learning`、`learning`、`extract`、`parsing` | 页面与链接价值、fast feedback、在线学习、词典和文本特征 |
| `benchmarks/g2`、`local_experiments/site_ai` | 独立评估、真实实验驱动、冻结输入与验收证据 |

按当前文件统计，宿主有 279 个 Python 文件、36,529 行；SDK 有 50 个 Python 文件、12,523 行；前端非测试 TypeScript 有 57 个文件、4,036 行。它们是审查范围的规模说明，不是逐行形式化证明。实验目录内大量冻结源码属于历史证据，不计为当前生产实现，也不应递归当成现行代码维护。

三条主流程为：显式请求或 Frontier/periodic → PackageRuntime → Cell/SDK → 保存与结算；归档查询 → graph 验证 → 已保存正文或 package render；生成候选 → exact commit 验证 → review → activation prepare 与发布事实同一提交。当前需求优先级依照 [AGENTS.md](../AGENTS.md)、[需求](requirements-and-framework.md)、[架构](architecture.md)和领域合同。本报告不把以前审计已经完成的删除重新计为新发现。

**先处理的实验流程偏离**

**1. 取消实验结果写回下一轮 GLOBAL_NOTES 的旧功能。**

[global_notes_controller.py](../local_experiments/site_ai/global_notes_controller.py) 第 62 行要求生成 “baseline for the next round”；第 99–111、140–143 行提供写回主项目 knowledge 的入口。[prepare_live.py](../local_experiments/site_ai/pixiv/prepare_live.py) 第 113–125 行清环境、重建数据库，却没有重置笔记；[run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 393、1239 行再冻结当前 knowledge，[round_inputs.py](../local_experiments/site_ai/round_inputs.py) 第 138 行将其用作新轮初值。因此，一旦使用该控制器的 apply，后续默认准备流程会继承上一轮产物。

应取消实验控制器“写回下一轮 baseline”的功能，将复盘意见与生成笔记留在当轮证据目录。新轮只加载明确版本的初始化模板，并记录模板版本。允许人工明确修改初始化默认值，但不能把本轮产物自动变成下轮输入。生产运行中的 AUTO/MANUAL notes 审核是另一项需求，不随此删除。当前需求文档中仍称跨轮共享 baseline 的段落也应更新，历史报告不重写。

**2. 删除完整 LLM 配置恢复后的默认全量覆盖。**

[prepare_live.py](../local_experiments/site_ai/pixiv/prepare_live.py) 第 86–90 行导出保存策略，随后 [llm_configuration.py](../local_experiments/site_ai/llm_configuration.py) 第 38–47 行把全部 profile 的 model、effort、timeout 改成同一组参数，并拒绝包含其他 adapter 的配置。CLI 默认值已经会触发改写，用户没有显式指定模型也会覆盖。第 144–147 行先恢复 saved 并读回，再恢复 effective 并读回，形成两套写入和核对。

默认应原样恢复完整配置及场景策略，只执行一次 PUT/GET 核对。若用户明确指定本轮覆盖，修改指定 profile、记录差异，再核对实际运行配置；不应悄悄抹平各场景模型和时限。可删除默认全 profile 改写和双重恢复。混合 adapter 阻断也应消除，但须先修改 `run_round.py` 第 1250–1251 行只准备单个 adapter 隔离 home 的逻辑：按完整策略涉及的全部 adapter 准备并冻结环境，才能移除阻断。这不是删除 API 导出、恢复、读回核对要求。

**3. 冻结运行已成立时，不再因当前工作树变化拒绝启动。**

[run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 1264 行恒设 `frozen_runtime=True`；[server.py](../local_experiments/site_ai/server.py) 第 119–127 行核对冻结 import，[round_inputs.py](../local_experiments/site_ai/round_inputs.py) 第 121–159 行让工具和知识指向冻结副本。但 `run_round.py` 第 1289–1303 行仍比较当前工作树，有变化就拒绝提交，要求另开一轮。同文件第 1001–1013 行又已将运行期间 checkout 变动降为观察信息。

应验证实际使用的冻结源码、配置、原则和必要外部输入。当前 checkout 的变化只记录，不阻断与它已经解耦的冻结执行。实际仍会使用的 provider 输入需独立核对，不能把所有 source-state 检查一起删。旧的冻结/非冻结双模式也可在核实全部入口后收敛。

**确定可删除或局部简化的代码**

**4. 删除没有生产消费者的 CaptureObserver 整条管线。**

[archive/writer.py](../src/aichiver/archive/writer.py) 第 29、48、134 行保留 Protocol、注入字段、解码与回调；[context/archive.py](../src/aichiver/packages/context/archive.py) 第 22、28 行和 [environment.py](../src/aichiver/packages/environment.py) 第 83、96、364、374 行逐层透传。唯一生产环境工厂 [factory.py](../src/aichiver/packages/factory.py) 第 49 行没有注入 observer，全仓只有专用集成测试注入假 observer。

可一起删除 Protocol、参数、字段、partial、条件解码分支和仅维护该能力的测试。现行页面分析与 fast-feedback Learning 有自己的有效调用链，不受影响。这比保留一套“将来可能用”的扩展点更符合当前要求。

**5. 删除 RunScope 中比较自身 token 的恒真检查。**

[packages/rpc.py](../src/aichiver/packages/rpc.py) 第 40–47 行保存 token 再比较调用参数。但 [cell.py](../src/aichiver/packages/cell.py) 第 205、325 行构造时使用 `lane.token`，第 270 行唯一生产调用也重新传入同一个 `lane.token`；进入 `_serve` 的消息已没有原始输入 token。它无法额外识别任何过期请求。

可删除 RunScope token 字段、构造参数、call 参数及判断。真正处理输入 token 的 `cell.py` 第 293–301 行 root/lane 查找、SDK active invocation 检查、取消检查和未知 endpoint 检查继续保留。

同函数第 53–54 行的“没有 stages 就直接执行”也只服务测试 fake。生产 serve、候选 validation 和 authoring sandbox 全部使用生产环境工厂，`environment.py` 第 201–207 行在 yield context 前无条件建立 stages；可直接调用 `context.stages.call()`。测试需要透传 stages 时，应在 fake 中提供，而非由生产代码保留第二条执行路径。

**6. 删除 Template Tree 中只由测试维持的旧 helper 子树。**

[derive.py](../src/site_package_sdk/template_tree/derive.py) 第 212、237、245 行的 `resolve → validate → enforce` 只有 wrapper 单测调用，`_POLICIES` 还重复维护计划编译层的策略名称。真实 derive 执行已经由 `plan._compile_derives`、`extract._assert_derived` 和 render 完成。[residual.py](../src/site_package_sdk/template_tree/residual.py) 第 173 行 `residual_replaced_bytes()` 也只有直接单测，生产统计已并入 `residual_quality()`。这些 helper 未从 Template Tree 顶层导出，现行脚本和文档无调用。

删除上述 helper 和专属测试；保留 evaluate、matches、编译及真实 derive policy 执行。不要把重复的策略外壳误当成必须兼容的第二套功能。

**7. Template Tree 对同一 residual 只做一次完整验证。**

[extract.py](../src/site_package_sdk/template_tree/extract.py) 第 217 行经 `validate_residual_masks()` 完成带 `rendered_len` 的 residual 验证；第 223 行紧接着调用 `residual_quality()`，后者在 [residual.py](../src/site_package_sdk/template_tree/residual.py) 第 193 行再做一次不带长度的、更弱的验证，中间数据未变化。

小型 `<p> hello </p>` 探针中，一次成功 `assert_extract` 的同一个 residual 被验证两次，参数依次为 `{'rendered_len': 12}` 和 `{}`。质量统计应直接消费已验证数据；保留外部 residual 入口、mask 检查及最终无损往返认证，不增加验证状态框架。

**8. Learning 故障降级只保留一个 owner。**

[context/parent.py](../src/aichiver/packages/context/parent.py) 第 25–46 行的 `OperationLearning` 已捕获预测服务异常并返回 unavailable 或空 lineage；生产环境固定提供该对象。`crawl/analysis/learning_status.py`（现已删除） 第 8–14 行和 [page_value.py](../src/aichiver/crawl/analysis/page_value.py) 第 85–89 行又包一次同样的 catch。

删除分析层重复 try/except、预测包装 helper 及由第二套 None fallback 引出的分支，保留 OperationLearning 能力边界的降级。`page_value.py` 第 36–42 行的特征提取异常是另一个来源，不能顺手删除；其静默吞掉全部算法异常的问题应改为明确的预期错误处理或可观察降级。

**9. Feature key 删除重复编码与恒假比较。**

[feature_keys.py](../src/aichiver/learning/feature_keys.py) 第 31 行 `bounded_feature_value()` 先做 UTF-8 编码并原样返回；第 47–48 行再次编码。decode 在第 77 行已经验证 payload 字节数，第 80 行完成严格 UTF-8 解码，第 83 行又调用 `bounded_feature_value(value) != value`。这个 helper 不做规范化，不等比较恒假，还多做一次编码。

编码入口生成一次 bytes 并验证；decode 在现有长度及 UTF-8 校验后只需检查非空。[link_features.py](../src/aichiver/learning/discovery/link_features.py) 第 151 行的前置字节长度计算也应与编码复用。保留 frame、版本、长度、非空及数值边界，删除的是同一事实的重复证明。

**10. 页面特征先去重、编码一次，并去掉每页对静态预算的自证。**

[topic/features.py](../src/aichiver/learning/topic/features.py) 第 259 行逐 occurrence 编码后才去重，第 264 行再编码保留词；bigram 的第 276/282 行、domain term 的第 296/299 行同样如此。一个小页面探针出现 39 次编码、21 个不同特征，最终也是 21 个特征。

应先去重，首次编码结果随 token 保留，选择后直接使用。第 370 行每页检查全局最大特征数也可收敛：当前各 channel 已逐项限额，预算总和精确等于 896，静态总预算应由同一组常量推导或在定义/测试处检查。保留 balanced selection、截断标志和各 channel 容量，不为省一次调用改变特征集合。

**11. 默认 asset discovery 不再构造无人消费的完整证据。**

[parsing/links.py](../src/aichiver/parsing/links.py) 第 550–570 行对每个 asset 无条件计算 surrounding text 和完整 DOM context，第 394 行相关逻辑包括祖先路径、容器位置和全文长度。默认业务消费者 `src/aichiver/learning/discovery/asset_scoring.py`（审计时路径；2026-10-24 已移除） 第 33–73 行只读取 kind、semantic text 和 region，[discovery.py](../src/aichiver/crawl/analysis/discovery.py) 第 128 行之后即转成候选。

一个 3 asset 小页面在 `html_evidence=False` 时仍计算 3 次 surrounding text 与完整 DOM。默认路径应只提取评分需要的数据。`extract_document_references` 是公共 SDK 能力，若要连公开 DTO 字段一起删除，需要单独确定接口范围；先优化默认路径即可，不必削减 SDK 能力，也不能删除 asset scorer。

**12. 运行期移除已被数据库策略覆盖的旧 LLM 配置通路。**

[authoring/factory.py](../src/aichiver/authoring/factory.py) 第 51–55 行同时传旧 config/timeout 与数据库策略；[service.py](../src/aichiver/authoring/service.py) 第 215–217 行还保留旧配置 fallback。但 [execution.py](../src/aichiver/authoring/execution.py) 第 84–105 行实际总从实时策略选择并覆盖模型和时限。[app.py](../src/aichiver/app.py) 第 226–231 行与 [llm_labels.py](../src/aichiver/crawl/learning/llm_labels.py) 第 45–47 行重复同样的双路构造。

环境字段仍被 [bootstrap.py](../src/aichiver/db/bootstrap.py) 第 47–55 行用于首次策略初始化，不能全部按死字段删掉。建议明确分为 bootstrap 默认与运行期策略：生产服务只接收 executor，首次实际 attempt 再确定 session 配置。去掉无效 fallback、参数传递和与当前策略无关的启动模型验证；bootstrap 继续验证自己的输入。checkpoint 中上次实际配置仍用于续接。

这也能消除现有歧义：`llm_labels.py` 第 57–65 行在不足证据 abstain 时使用旧默认模型作为 provenance，成功调用却在第 121 行使用实际模型。没有模型调用的 abstain 不应冒充使用了环境模型。

**13. 删除任务列表刷新向其他列表无条件扩散的流程。**

[JobList.tsx](../frontend/src/features/site_ai/components/JobList.tsx) 第 29–33 行在存在活跃任务时每 2.5 秒读取列表；第 44–50 行只要 `dataUpdatedAt` 改变，就使域名和 package 查询失效，即使 job 数据完全没变。配合 [PackageRegistry.tsx](../frontend/src/features/site_ai/components/PackageRegistry.tsx)，可连带刷新 package 列表和 deployment 内容。选中任务本身还有独立详情轮询，应用外壳另有周期刷新。

使用当前 QueryClient 的纯内存探针确认：两次返回同一个对象，`same_data_reference=true`，但 `data_updated_at_changed=true`。因此该 effect 确实按请求完成频率触发，而不是按业务事实变化触发。应在 job 状态、归属或 revision 变化以及用户 mutation 后定向刷新；普通实时轮询保留。无需引入 WebSocket 或新的缓存协议。

**14. 归档输出层消费已验证 graph，cursor 不重复保存可推导的时间。**

[api/archive/history.py](../src/aichiver/api/archive/history.py) 第 101 行已经过完整 graph 验证，[archive/persistence/graph.py](../src/aichiver/archive/persistence/graph.py) 第 134 行保证 POST request artifact 和 Content-Type 完整；第 153 行 formatter 再检查这两项 None，生产路径不可达，可以删除这一重复分支。graph 入口与 URL identity 绑定检查保留。

同文件第 187–210 行把 Capture ID 已编码的完成秒再写进 cursor，然后解码 ID 对比两者。可将 cursor 收敛为 kind 与 id，在边界按 canonical Capture ID 范围及 slot 校验后直接推导时间，删除冗余字段及其一致性检查；仍按原来的时间、kind、id 顺序分页，不能直接改成全局 ID 排序。cursor scope/filter 校验继续保留。`capture_cursor_filter` 的内部时间范围分支，应在统一边界后再核对哪些已不可达。

**15. 一次性轮次脚本退出活跃工具集合，报告从单份验收事实生成。**

当前 `local_experiments/site_ai/pixiv` 顶层带 `rNN` 的脚本共 50 个、8,612 行。它们不是 8,612 行可直接删除的生产代码，而是重复维护和混淆现行入口的来源。[live_r16.py](../local_experiments/site_ai/pixiv/historical_scripts/live_r16.py) 与 [live_r17.py](../local_experiments/site_ai/pixiv/historical_scripts/live_r17.py) 第 12–16 行硬编码轮次路径和样本，并复制连接、重试、配置核对与报告流程。[finalize_r17.py](../local_experiments/site_ai/pixiv/historical_scripts/finalize_r17.py) 第 54 行把相同 evaluation 写成两份，第 56、62–63 行又硬编码若干统计及总结。

建议保留参数化公共 driver、站点/候选特有的验收适配，以及一份结构化验收事实。一次性脚本跟随对应轮次归档，报告从该事实生成。每条脚本原则仍应逐项记录符合、违反、未验证或不适用，并附证据。这里删除的是重复实现和手工抄写的机械统计；原则符合性判断仍可能需要人工审查，不能全部自动推导。旧轮结论不能按新版原则重算。

**16. 删除先 resolve 后检查 symlink 的无效防御。**

[run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 448–450、503–504 行先 `Path.resolve()`，再 `is_symlink()`。正常软链接已经被解引用，这个判断查不到原路径是否为链接。

若只需要固定真实路径，保留 resolve，删除无效判断。若确实要求拒绝原输入软链接，应明确该要求并在 resolve 前检查，而不是继续保留一个看似严格、实际无效的条件。

**17. G2 probe 内部计数直接累加，把验证留在 event 和外部输入边界。**

[runtime_trace_wrappers.py](../benchmarks/g2/learning_frontier/runtime_trace_wrappers.py) 第 139–147 行先验证本机 `perf_counter()` 差值，再在 `_add_time` 校验同值与累计值；第 731–769 行对内部整数、len 和自增重复检查类型及非负等条件，多处还在立即调用之前检查 callable。随后 [runtime_trace.py](../benchmarks/g2/learning_frontier/runtime_trace.py) 第 530–550 行的 RuntimeEvent 又做完整事实校验。

内部 probe 可以直接累加，event 构造和外部 artifact 解码负责有效性检查。保留计数上限、一次性 probe 状态、场景对应、来源证据、train/validation 隔离和 sealed/Gate 检查。此项减少的是测量工具对自己的重复验证，不应删掉 G2 或据此取消产品评估门。

**18. 结构化 LLM 结果统一解析 owner，避免 schema 与模型两套验证。**

[adapters/cli.py](../src/aichiver/authoring/adapters/cli.py) 第 108 行用 jsonschema 校验最终结果；[service.py](../src/aichiver/authoring/service.py) 第 275、340、455 行随后又用 Pydantic 解析。后者还有跨字段业务约束，因此前者不能替代后者。

建议由单一响应类型生成发给 provider 的 JSON Schema，并负责最终解析和业务校验。此项需要调整共享会话、页面标注等所有 adapter 消费者后再删除重复入口，不能直接删后置校验。jsonschema 当前唯一生产调用在此；完成统一后再决定是否降为测试依赖。收益是减少合同漂移与重复机制，未测量它对模型调用总耗时的影响。

**低优先级清理与需要先取舍的部分**

可以顺手删除 [api/replay.py](../src/aichiver/api/replay.py) 的空 `/api/replay` router 与 [api/app.py](../src/aichiver/api/app.py) 对它的挂载：实际路由全部注册在 render_router，AST 核对空 router 没有任何装饰器。少量纯转发 helper、CLI 的 `getattr(args, "固定字段")` 可在相关模块改动时直接化，不值得单独开展目录重构。

源码分页仍同时传 total、offset、content_bytes、has_more 和 next_offset；[pages.ts](../frontend/src/features/site_ai/pages.ts) 再核对其一致性。可在下一次接口改造时减少互相推导的字段，保留 revision、连续性和字节边界。此结论不适用于没有 total 的一般 keyset 分页；此前已完成的“新页只编码一次”也不应重复报告为未修问题。

以下项目有实际行为取舍或并发前提，不列为可直接删除：

| 事项 | 已知事实 | 决策边界 |
|---|---|---|
| Artifact SAVEPOINT | [shared.py](../src/aichiver/archive/artifacts/shared.py) 第 28–38 行在 content-key advisory lock、二次查询后仍做冲突恢复 | 若取消 package 绕 writer 直接插入 Artifact 的自动竞争恢复，可改 add/flush。若继续支持则保留。此前审计已经指出该未决项，本轮不把它冒充新发现 |
| 模型多层锁 | runtime、family、ensemble、member 各有同步 | 唯一 owner 下可能冗余，但需核对 checkpoint guard 和 benchmark 独立并发；只能作为 ownership 重构，不能逐个盲删锁 |
| 提交前 validation Runtime | 与 serve 分开持有短命资源 | 要统一需比较请求桥接、锁、取消及环境；可编辑目录、exact commit、activation prepare 分别对应不同边界，不是三次重复验证 |
| SQLite 测试适配 | [models/console.py](../src/aichiver/db/models/console.py) 第 42、44、94 行仍有 sqlite_where/JSON variant，authoring unit fixture 实际依赖它们 | 产品只支持 PostgreSQL，但现有适配并非无消费者。若去掉，应把依赖真实数据库语义的测试改用隔离 PostgreSQL，其余用内存 fake；不能只删适配后保留失真的测试 |

Artifact 这项取舍的具体例子是：两个脚本通过 SDK 保存同一张图片，现有锁已经可以处理；另一个脚本若跳过 SDK，直接用 SQL 插入平台文件记录，则可能抢先写入。额外 SAVEPOINT 会让正常写入的一方从这次冲突中自动恢复。删除它只会使这种绕过约定的冲突报错，数据库唯一约束仍在；不限制脚本用 SQL 管理自己的业务表，也不增加 SQL 权限拦截。用户随后已明确选择取消这项额外补救，已按此实施。

**不应删除的验证**

- 外部 HTTP、LLM 输出、checkpoint、Git/candidate 和文件内容进入系统时的有效性检查；已经验证过的内部结果则应由后续代码直接消费。
- exact candidate/review/activation 身份、当前 revision 绑定、真实数据库 PK/UNIQUE/FK、URL digest 碰撞复核、Capture graph 和归档正文完整性。
- COMMIT acknowledgement 不确定时的事实确认、失败独立结算、Capture/标签 CAS、取消监督、进程树清理，以及不同时间点的 dispatch 资格重查。
- 所有模式共用的 fast feedback；当前 disabled 不说明 Learning、人工审核、自动词和 G2 无用，也不构成 Gate 已通过。
- 每轮真实实验的重置、完整 LLM 配置导出恢复读回、输入冻结、当轮原则逐项验收；平台保护表名继续由 metadata 与迁移表生成并注入 prompt，不添加 SQL 拦截、手写表名清单或运行时 schema 巡检。

**原审查建议实施顺序与验收**

先修第 1–3 项实验默认流程，使后续实验输入可解释。随后删除第 4–9、16 项死接口、恒真条件及重复验证，并将专门构造这些不可能内部状态的镜像测试一起删除。再优化第 10–14、17 项的特征、解析、配置、刷新与表示；最后整理第 15、18 项跨模块工具和响应解析入口。无需新建通用校验框架、配置层或事件系统。

验收围绕真实行为：冻结运行不受无关 checkout 修改阻断；完整配置原样恢复；新轮不继承上一轮 notes；归档与 fast feedback 正常；过期 RPC 仍被真正的 dispatch 拒绝；Template Tree 无损往返；特征集合和预算一致；job 变化触发关联刷新、数据未变时不产生级联刷新；分页保持同秒 GET/POST 顺序；LLM 跨字段错误仍被拒绝。schema 如有修改，应按规则重建数据库，不做旧结构兼容。

本轮通过全仓引用、生产调用链、当前合同及测试消费者交叉检查，并执行了小型内存/调用计数探针：Template Tree 两次 residual 验证、页面特征 39 次编码对应 21 个特征、3 个 asset 的无用 context 构造、QueryClient 相同数据仍更新时间戳、50 份轮次脚本计数。探针只证明这些局部机制，不代表端到端性能改善。没有运行真实模型、站点抓取、数据库写入或负载压测，也没有把历史测试数字作为本轮回归结果。

报告新增后，文档路径与链接检查通过：`tests/contract/test_docs_paths.py`、`tests/contract/test_repository_structure_doc.py` 共 4 项。它们只验证报告引用，不代表上述建议已实施或业务回归已完成。


**2026-10-23 实施记录**

按用户确认，仅实施第 4–18 项、低优先级清理及 Artifact 额外补救移除。第 1–3 项实验输入流程、模型锁、validation Runtime 合并及 SQLite 测试适配保持原决策范围。本轮没有修改平台 schema，也没有运行真实站点或模型实验。

- 移除 CaptureObserver、RunScope 自身 token 比较和无 stages 备用分支、Template Tree 旧 helper、重复 residual 验证、分析层重复 Learning 降级。特征提取失败仍可降级，并记录异常。
- 特征先去重并复用编码，静态预算由 channel 限额推导。默认 asset discovery 只构造评分需要的数据，公共解析入口仍默认提供完整证据。
- 运行期 LLM 由数据库场景策略的 executor 决定；环境模型只用于首次初始化。响应类型生成 provider schema，并在 adapter 完成一次 Pydantic 解析与跨字段校验；服务消费已解析结果。未调用模型的 abstain 不再标记为使用了默认模型。
- JobList 依赖实际查询数据变化刷新关联列表，移除按请求完成时间触发的重复失效；保留活跃任务轮询。归档 formatter 使用已验证 graph，history cursor 只保存 kind/id，并保留同秒 kind 排序。
- 一次性轮次脚本移入 `local_experiments/site_ai/pixiv/historical_scripts/`，现行入口继续使用参数化 driver 和结构化验收结果生成报告。历史人工判断与冻结证据保留。移除 resolve 后无效的 symlink 检查，以及 G2 probe 对内部计数和时间的重复自检。
- 删除空 replay router、纯转发 selection/error helper、CLI 对固定 argparse 字段的 getattr。源码文件列表及正文分页删除可推导的 has_more/next_offset；保留总量、offset、字节数及 revision、连续性和字节边界。一般 keyset 分页合同不变。
- Artifact 在 content-key 锁内二次查询后直接 add/flush，保留唯一约束，取消绕 writer 直接写表时的 SAVEPOINT 自动恢复。

本轮验证结果：

- 后端完整单元与合同测试：`python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib tests/unit tests/contract`，**3277 passed**，包含 G2 回归。最终删除 schema 转发 helper 后的相关定向测试 **102 passed**。
- 隔离 PostgreSQL 集成测试：三组不重复选集共 **254 passed**（68 + 68 + 118），覆盖历史分页、Artifact 去重与直接写表冲突、package stages/RPC/事务、归档持久化与读取、候选源码、authoring、Learning 及 Frontier 组合。使用专用测试连接创建临时数据库，没有重建应用数据库。
- 前端完整测试：`npm test`，**84 passed**；`npm run build` 成功。
- Authoring、配置与实验冻结工具的定向测试 **522 passed**；补充真实 adapter 解析入口的模拟进程测试覆盖跨字段错误、共享初始化与子会话合同，不调用模型。
- 50 份历史脚本逐文件对照实施前备份，只有路径层级和内部 import 重定位，没有改写验收结论；AST 检查通过。
- 页面与链接特征小型对照保持特征集合和截断标志一致；页面示例由 39 次编码降至 21 次。此局部计数不作为端到端性能结论。
- 文档路径与链接测试通过；本轮根节点修改文件的 Ruff F 类检查、`git diff --check` 通过。

以上结果仅说明本轮测试覆盖范围通过，不替代真实站点全流程实验。
