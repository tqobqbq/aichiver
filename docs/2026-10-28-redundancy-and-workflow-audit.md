# Aichiver 代码与流程精简审计

审计日期：2026-10-28。基线是当时工作树，包含已有未提交修改。初次审计只增加报告；随后按用户授权实施第 5–20 项，结果见文末实施记录。第 1–4 项及需取舍的行为尚未修改。

目前最应处理的是实验评价链：源码关键词评分形成了第二套设计偏好和发布门禁，冻结输入又被不同表示重复判等，已经出现确定性误判。生产代码的剩余精简空间主要是内部结果重复处理、无消费者状态、失效兜底和重复查询。没有证据支持删除归档、Frontier、Learning、Template Tree、站点 package 或发布流程这些主功能。

本文列出 20 组具体发现，区分直接精简、局部优化和需要取舍的行为。10-23 已落实的 CaptureObserver、RunScope 自身 token 比较、LLM 双解析、重复 residual 校验等不再计入。第 3、4 项是旧审计中尚未解决的遗留。旧审计关于取消跨轮 GLOBAL_NOTES 继承的建议已被当前 AGENTS.md 覆盖，本轮不沿用。

**项目目的与职责**

Aichiver 是由站点应用承担采集业务的归档平台。平台负责身份、持久化、共享资源、调度和发布；package 负责站点抓取、业务结构、发现、归档、render、periodic 与 frontend。可信 package 的进程边界用于执行和清理，不是权限沙箱。

| 范围 | 核心职责 |
|---|---|
| `api`、`cli`、`application`、`frontend` | 运维与操作入口；在线 CLI 通过 HTTP 复用 serve |
| `app.py`、`crawl/coordinator`、`frontier`、`periodic` | 单应用资源 owner、扫描、fast feedback、周期任务及后续结算 |
| `packages`、`site_package_sdk` | 常驻 Cell、RPC、阶段事务、取消和默认处理能力 |
| `archive`、`capture`、`db` | URL/Capture/Artifact 身份、限速、保存与离线回放 |
| `authoring`、`packages/source` | LLM 生成修复、Git 候选、exact commit 验证、审核和 activation |
| `learning`、`crawl/learning`、`extract`、`parsing` | 特征、在线模型、词表、页面与链接价值 |
| `benchmarks/g2`、`local_experiments/site_ai` | 独立评估、真实实验、冻结输入及验收证据 |

三条主流程是：请求或调度 → Runtime/Cell/SDK → 保存及调度结算；归档查询 → graph/正文验证 → 离线读取或 package render；生成候选 → exact commit 验证 → 审核 → activation prepare 与发布事实原子提交。

本轮文件统计：宿主 280 个 Python 文件、36,929 行；SDK 50 个 Python 文件、12,560 行；前端非测试 TypeScript 57 个文件、4,017 行。它们说明规模，不代表逐行形式化证明。实验冻结源码和历史脚本不能作为当前生产代码重复计数。

**优先处理的流程问题**

**1. 删除源码关键词评分作为设计验收和发布门槛的机制。**

[evaluate_round.py](../local_experiments/site_ai/pixiv/evaluate_round.py) 第 66 行把源码汇成 `SourceFacts`，第 288–479 行通过 `primary key`、`title`、`caption`、`novel`、`original_url` 等词判断实体存储、正文完整性和业务覆盖。第 558 行另外维护 96/192 KiB 源码阈值，第 35 行维护依赖白名单，仍包含旧 SDK 名称，却把现行合同允许的 `aichiver` 和未列出的第三方导入算作额外依赖，在第 569–584 行扣分。它没有读取当轮冻结的设计原则。

这套检查不能证明功能成立。纯内存探针给真实 `SourceFacts` 输入一个不执行的 SQL 字符串及一行字段名注释，没有任何数据库实现，`_add_storage_findings` 仍给出 **35/35、8 项全部通过**。

第 740 行用总分和 critical findings 形成 `qualified`；[activate_round.py](../local_experiments/site_ai/pixiv/activate_round.py) 第 445–452 行读取 `evaluation.json`，第 140–143 行据此阻断 activation，另设 `--accept-unqualified` 绕过。它既可能放过空实现，也可能拒绝合理实现，然后引出额外绕过流程。

应删除词法分数、资格结论及其发布门，连同不再需要的绕过参数。词法搜索如保留，只能作为找代码的线索。设计验收使用当轮冻结的 `script-design-principles.md`，逐项记录符合、违反、未验证或不适用，并关联真实证据。现有 exact commit validation、审核、activation prepare 和证据缺失处理继续保留；删分数不代表自动允许发布未验收候选。

**2. 冻结前后摘要的重复判等必然误判当前新格式。**

[run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 1259 行固定 `frozen_runtime=True`，第 1275 行将第 529 行的 summary 写为初始摘要，字段是 `profile/git_head/file_count/total_bytes`。[server.py](../local_experiments/site_ai/server.py) 第 80 行报告冻结启动；driver 第 1320 行接收后，轮末第 998–1008 行改写最终摘要为 `file_count/total_bytes/source_root`。

[evaluate_round.py](../local_experiments/site_ai/pixiv/evaluate_round.py) 第 643 行直接比较这两个字典，键集合不同就返回 `formal input snapshots differ`；第 506 行另有一次同类比较。只要走这条完整冻结报告路径，即使真实文件完全未变，这个检查也不能通过。

内存探针令文件数、字节数一致，且 `formal_inputs_changed_during_round=False`，仍复现该错误。现有测试用的是前后同结构的旧 fixture，未覆盖 driver 的真实输出。

应由实际冻结文件核对产生一份结论，评价器消费该结论；删除对不同展示摘要的二次相等证明。保留真实文件比较、运行 import 根目录和候选身份验证。

**3. 冻结执行已经成立后，删除可变 checkout 对实验的否决权。**

[run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 1287–1301 行 `_check_pre_model_inputs` 比较当前工作树与 baseline，第 1326 行在已接收冻结启动事实后仍无条件调用。工作树变化因此会阻止首次提交。

轮末第 984–995 行又先扫描当前 checkout，再在第 998 行后用冻结源码结果覆盖；如果前面的工作树读取失败，第 1017 行会直接把实验判为 inconclusive。这个流程让与执行输入解耦的开发活动影响本轮结论。

应只把本轮实际使用的冻结宿主、冻结工具/知识和 provider 输入用于资格判断。当前工作树若要记录，可以作为可失败的观察信息。实际 provider 输入仍需独立核对，不能一起删。此项是 10-23 遗留，尚未完整落实。

**4. 删除完整 LLM 配置恢复后的默认全量覆盖和第二次恢复。**

[llm_configuration.py](../local_experiments/site_ai/llm_configuration.py) 第 38–47 行 `experiment_policy` 把全部 profile 的 model、effort、timeout 改成同一组值，并拒绝混合 adapter。[prepare_live.py](../local_experiments/site_ai/pixiv/prepare_live.py) 第 86–90 行调用它，第 152–155 行先恢复 saved 并读回，再恢复 effective 并读回。命令行默认值也会触发覆盖。

这与当前 AGENTS.md 的完整用户配置继承要求不符。默认应原样恢复配置和场景策略，一次 PUT/GET 核对即可。明确指定本轮覆盖时，只改所选 profile/字段并归档差异，不应抹平其他场景。取消混合 adapter 阻断之前，需让隔离 home 准备和冻结覆盖策略中涉及的全部 adapter。

API 导出、恢复及读回核对是必要边界，删除的是默认改写和重复恢复。这也是旧审计尚未解决的遗留。

**可直接精简的生产代码**

**5. 删除 RPC send 中与现行协议不匹配的异常兜底。**

[rpc.py](../src/site_package_sdk/rpc.py) 第 49–60 行假设顶层消息是 `("error", exception, traceback)`，序列化失败后替换第二项。但第 67–79 行 `error_message` 已处理异常可序列化性，实际错误随后嵌在 [cell.py](../src/aichiver/packages/cell.py) 第 278 行的 `reply` 或第 559 行的 `callback_result` 中。

生产真正的顶层 `error` 在 cell 第 500、536–546 行使用标量错误记录，第二项是 category 或 token，不是异常。这段兜底没有保护实际错误路径，还沿用了错误的消息形状。现有不可序列化异常测试也在进入 send 之前完成了降级。

可将 send 收敛为编码并发送，保留 `error_message` 的错误传输处理、真实序列化失败和调用清理。

**6. HTTP 响应直接携带已知分类，避免反复构造和规范化。**

[http.py](../src/aichiver/infra/http.py) 第 325–340 行每次先创建 `FetchedResponse`，随后 `dataclasses.replace` 加上类型；replace 又执行 [state.py](../src/site_package_sdk/state.py) 第 86 行的 `__post_init__`，重复 Content-Type 规范化及 headers/cookies 拷贝。HTTP 第 401–402 行拒绝分支再次调用 `received_response()`，再做一次 replace。

使用 MockTransport 和 28 字节 HTML 的调用计数：无准入回调构造 **2 次**，准入通过 **4 次**，拒绝 **5 次**。没有访问网络。

可在构造时直接传入已知 kind/MIME；准入前对象在拒绝分支复用。提前准入和收完正文是不同阶段，不能为了减少对象而提前读完整正文；公开 `FetchedResponse` 构造边界的规范化仍保留。不需要引入 trusted 标志或另一套响应类。

**7. 冻结词表只规范化一次，内部匹配直接消费它。**

[keyword_matcher.py](../src/aichiver/keyword_matcher.py) 第 40 行构造 immutable snapshot 时已经规范化、去重并验证总预算；[features.py](../src/aichiver/learning/topic/features.py) 第 235 行又把它拆成 iterable，经过第 179–183、392–407 行重复处理。[lexical.py](../src/aichiver/extract/primitives/lexical.py) 第 292–302 行 counts 规范化词，随后第 322–327 行 spans 再规范化同一批词。

小型内存计数中，5 个冻结词在一次页面抽取中分别规范化 3–4 次，其中至少 3 次来自固定调用链。可分开外部 iterable 的规范化入口和内部已规范化词的匹配路径。保留 Unicode/字素语义、外部输入验证、特征预算及截断行为。

**8. 删除无消费者状态和宿主侧用完即弃的复制。**

[state.py](../src/site_package_sdk/state.py) 第 234 行 `submission_results` 仅由 [discovery.py](../src/aichiver/crawl/analysis/discovery.py) 第 90 行追加，生产无读取；第 236–237 行 `metrics/metadata` 是无生产或文档消费者的空槽。宿主 [analysis/__init__.py](../src/aichiver/crawl/analysis/__init__.py) 第 34 行复制 capture refs，[page_value.py](../src/aichiver/crawl/analysis/page_value.py) 第 51 行保存 page_features，但该宿主流程最终只返回原结果和 page_extraction。

可删空槽、无人读取的累计列表及宿主无用赋值。`page_features` 本项只删除宿主侧赋值，不扩大为删除 SDK 字段和 `replace_response()` 的失效处理。SDK hooks 真正消费的 `capture_refs` 等字段需保留，不应把宿主赋值无用扩大为整个 SDK 状态无用。URL 持久化和 fast feedback 也不受影响。

**9. 删除 Template Tree 无消费者的全局 anchor 唯一性统计。**

[plan.py](../src/site_package_sdk/template_tree/plan.py) 第 58 行 `unique_in_template` 没有读取；第 485 行全局 Counter 仅供第 497 行写入这个字段。删除字段、统计及参数即可。

`unique_in_scope` 在 [extract.py](../src/site_package_sdk/template_tree/extract.py) 第 1286 行实际参与匹配，必须保留。这个删除不影响 Template Tree 的归纳、抽取或往返验证。

**10. Capture ID 使用一套 canonical 解码，消除已经漂移的重复实现。**

[capture_identity.py](../src/aichiver/capture_identity.py) 第 70 行 `parse_capture_id_wire` 检查 canonical 十进制和 BIGINT 上限；[results.py](../src/site_package_sdk/results.py) 第 101 行 `CaptureRef.from_public_json` 自写同类字符串验证，却漏掉上限。

历史文件 `api/captures.py`（2026-11-03 已随 Capture Detail 端点移除）第 37 行使用前者，[package_render.py](../src/aichiver/api/package_render.py) 第 52 行使用后者。内存探针输入 `9223372036854775808`：前者拒绝，后者接受。

应由 CaptureRef 复用 canonical ID parser，保留它自己的 kind/对象结构检查。这样减少重复代码，同时统一真实外部边界；不是取消 ID 验证。

**11. 删除 Review SQL 后对同批结果的重复资格过滤。**

[review.py](../src/aichiver/crawl/learning/review.py) 第 138–140 行已要求 `suppression_reason IS NULL`，第 184 行又用 [review_payloads.py](../src/aichiver/crawl/learning/review_payloads.py) 第 18–19 行的 `not state.suppression_reason` 过滤同批结果，中间没有重读资格。

可删除第二次过滤及这个无其他生产调用的 helper。保留 SQL 条件，以及实际提交标签时持锁重查和 Capture CAS；后者发生在不同时间，不能删。

**12. Review 读取 latest Capture 与 graph 复用已有单查询入口。**

[review.py](../src/aichiver/crawl/learning/review.py) 第 454 行逐条获取 evidence，第 517–525 行对每条先查 latest Capture ID，再查 graph。[selection.py](../src/aichiver/archive/replay/capture_lookup/selection.py) 第 103–114 行已有 `latest_capture_selection`，可在一条语句完成相同选择和 graph 读取。

先复用已有入口，将这部分每条两次查询降为一次；列表还可使用现有批量 graph 查询，但要保留逐项缺失/损坏的现有处理语义。不要用“批量优化”删除 graph/正文完整性，或让一个损坏项改变整个列表原有行为。未测量数据库端到端耗时。

**13. LLM 标签删除同一不可变证据的中间重复检查。**

[llm_labels.py](../src/aichiver/crawl/learning/llm_labels.py) 第 68–77 行已根据 `request.skip_reason` 在证据不足时退出；request/features 是不可变值。模型返回后第 121–126 行调用 [providers.py](../src/aichiver/crawl/learning/providers.py) 第 124 行，再检查同一 evidence 条件；[review.py](../src/aichiver/crawl/learning/review.py) 第 360 行写入入口仍有校验。

provider 可以在响应模型解析后直接构造 PageLabelDecision，去掉中间包装。调用前跳过和统一写入入口的验证保留；写入入口也服务人工标签，不能把它一并删除。锁内 Capture 对比另保护时序变化，同样保留。

**14. 标签日志删除恒等结果与恒空字段。**

[llm_labels.py](../src/aichiver/crawl/learning/llm_labels.py) 第 127–131 行同时保存 `parsed` 和 `normalized`，二者都来自同一 Pydantic 结果的 direct/discovery 值；`normalization_reasons` 恒为 `[]`。全仓消费者只有镜像断言，没有业务读取。

保留原始响应、一次解析结果、调用元数据和实际 label_outcome，删除重复结果及空 reasons。历史日志不改写。

**15. 手动 Capture 直接消费完成回执，取消成功后强制详情读取。**

[ManualCapture.tsx](../frontend/src/features/crawl/components/ManualCapture.tsx) 第 13–19 行 `hydrateCapture` 在 POST 成功后强制 GET 详情；第 54–64 行把两步放入同一个 mutation，详情 GET 失败会显示 `Capture failed`，成功回执也无法进入 receive。用户可能据此重交已经发生副作用的请求。

其目的主要是第 74 行获得 replay 时间，但后端 [processing.py](../src/aichiver/crawl/processing.py) 第 31–35 行已返回 `finished_at` 和 Capture identity，[capture_requests.py](../src/aichiver/crawl/capture_requests.py) 第 142 行返回 URL。应补齐前端响应类型，直接消费这些事实。完整详情若需展示，使用独立 query；详情失败不能改变已完成的采集结论。

**测试与辅助层精简**

**16. 删除靠拼接源码字符串证明前端行为的测试。**

[test_web_console_shell.py](../tests/unit/api/test_web_console_shell.py) 第 14 行拼接所有 TS/TSX，包含前端测试文件；第 78、94、118 行断言路由、文案和旧 API 字符串。把字符串放进注释或 fixture 就能通过，不能证明页面可达或请求实际发生，却会阻止正常文案和结构调整。第 145 行还固定检查早已删除的 vanilla 目录。

可删这些源码文本与历史删除清单断言，以及 [test_deployment_assets.py](../tests/unit/api/test_deployment_assets.py) 第 35 行只保护文案的断言。保留实际 HTTP、静态资产挂载及现有 React 页面/API 行为测试。Runtime owner、跨 origin 等有明确架构目的的合同测试不属于这一删除范围。

**17. 合并没有独立职责的小层和无人使用的字段。**

| 位置 | 证据与精简方式 |
|---|---|
| [keyword_matcher.py](../src/aichiver/keyword_matcher.py) 第 113–134 行 | `AtomicKeywordMatcher` 只包装一个引用；唯一生产 owner 是 `crawl/learning/keyword_matcher.py`，已有锁与发布逻辑。wrapper 的 match 无生产调用，replace 返回值无人用。owner 直接持有 snapshot，保留 immutable snapshot 验证及读取不可变引用的方式，不给每次读取新增锁 |
| [llm_config.py](../src/aichiver/api/authoring/llm_config.py) 第 94 行 | 响应 `fallback_categories` 只有 TS 声明和 fixture，无生产消费者。删 wire 字段与对应 import/types，保留 executor 内真正的 fallback 分类 |
| [review.py](../src/aichiver/crawl/learning/review.py) 第 284 行与 [stream.py](../src/aichiver/crawl/learning/stream.py) 第 169 行 | 对 provider 使用 `getattr(..., lambda: 5)` 兼容缺方法对象；唯一生产 provider 已实现 concurrency_limit。补齐 Protocol/fake 后直接调用；provider 为 None 的真实分支单独保留 |
| [plan.py](../src/site_package_sdk/template_tree/plan.py) 第 947、984–986 行 | `value_range` 与 `range` 为同义配置，前者没有实际配置消费者，还引出“双字段冲突”检查。保留一种拼法即可 |
| [request_identity.py](../src/aichiver/request_identity.py) 第 288–292 行 | 只在创建一个 boundary 映射时捕获 MemoryError 返回 None，随后仍需分配完整 output 和 bytes，未形成可靠低内存恢复合同。删除这一局部吞异常，正常传播；保留真实输入的深度/大小边界 |

这些是随相应模块修改即可完成的小项，不值得另建抽象或重排目录。

**18. G2 对已冻结事件的投影不必再次冻结和验证全部结构。**

[runtime_trace.py](../benchmarks/g2/learning_frontier/runtime_trace.py) 第 538–550 行先冻结结构化字段，再经 `_validate_fact_values` 第 1408 行对这些结构再次调用 freeze，丢弃新副本。collector 第 1001 行调用 `runtime_event_oracle_facts`，第 1103–1114 行把已验证事件投影重新送入外部 oracle 构造器，又验证并复制。

内存探针中，一个 ShadowCaseEvent 的四个结构字段在构造时共 freeze **8 次**；仅投影该不可变事件又调用 freeze **6 次**，其中两次结构处理属于重复检查，另包含标量字段处理。

可在构造边界冻结一次，内部投影直接取字段。独立 expected oracle 的校验、观测与 oracle 比较、跨事件顺序、外部 artifact 解码、train/validation 隔离、sealed 和 Gate 均保留。不能把“事件内部已验证”等同于“观测满足预期”。这不同于已完成的 probe 计数自检清理。

**19. 收拢残留历史工具，删除当前候选路径猜测。**

[review_storage_live.py](../local_experiments/site_ai/pixiv/historical_scripts/review_storage_live.py) 第 2、324 行绑定旧 r03 和特定存储版本；[review_periodic_storage.py](../local_experiments/site_ai/pixiv/historical_scripts/review_periodic_storage.py) 第 17 行、[inspect_retry_pending.py](../local_experiments/site_ai/pixiv/historical_scripts/inspect_retry_pending.py) 第 18 行固定旧轮路径。后者 import 顶层直接连库执行。当前 driver 没有消费者，唯一内部调用是旧 periodic 工具引用旧 storage 工具。

应归入已有 historical_scripts，保持原文和原轮证据，不当作当前通用入口继续维护。历史代码里的站点字段、hash 或结论不能按当前原则重写。

当前 [evaluate_round.py](../local_experiments/site_ai/pixiv/evaluate_round.py) 第 194 行还会从 report 路径退到多个旧布局，最后递归寻找 router/lifecycle。现行 [run_round.py](../local_experiments/site_ai/pixiv/run_round.py) 第 1180、1204 行已经从 exact Git commit 导出并记录唯一 candidate_root。可删这些猜测；候选证据缺失就明确报告，不能误选嵌套 fixture 或示例。

**20. 当前合同减少重复状态描述，避免旧要求驱动新代码。**

[requirements-and-framework.md](requirements-and-framework.md) 仍称 Learning 当前 disabled、暂无 Gate 证据；[README](../README.md)、[architecture.md](architecture.md) 与实际 [policy](../config/topic-learning-policy.json) 则为 active。架构还保留同包全串行、单同步 RPC 栈及一次根事务提交的旧描述，与当前代码和最高需求中的并发、多路复用、阶段提交冲突。

应把并发、事务和学习模式的权威描述放在各自合同，其他文档引用；静态文档尽量不复制可直接查询的“当前模式”。Learning 的实验启用与生产 Gate 规则需要明确区分，不能由这次审计擅自切换配置，也不能从 active 值推断 Gate 已通过。

旧报告保留其基线和历史结论；只修正当前文档及导航。尤其不能根据旧报告机械清空 GLOBAL_NOTES：当前规则要求每轮冻结最新审核版，轮末整份审查并保留合格可泛化经验。

**需要先取舍的行为**

| 事项 | 当前事实 | 需要决定的边界 |
|---|---|---|
| 未取得目标 admission 就放行 | [parent.py](../src/aichiver/packages/context/parent.py) 第 79 行把任意 CallDeferred 转成全 True；[packages.py](../src/aichiver/packages/context/packages.py) 第 41–42 行、[urls.py](../src/aichiver/packages/context/urls.py) 第 492–493 行对 modifying/unavailable 直接放行。集成测试明确保护此行为，但最高需求要求目标 exact True | 严格等待目标判断，还是明确允许先保存待准入 URL、稍后重查。不能同时宣称两者成立，也不能将当前 True 视作真实准入证据 |
| 域名身份插入失败后的自动恢复 | [url_persistence.py](../src/aichiver/db/url_persistence.py) 第 268–278 行在 ON CONFLICT DO NOTHING 外还有 SAVEPOINT，用于其他 integrity failure 后继续使用事务 | 是否仍支持这种失败后继续执行。若取消该恢复承诺可删；第 288 行用于 URL 与 state 原子性的 SAVEPOINT 是另一回事，不能一起删 |
| 第三方构建源 hash 校验 | [setup.py](../setup.py) 第 12–17 行每次构建校验 vendor SHA-256；当前最高需求的批准例外没有列出此用途 | 它有固定上游源码的用途，不能仅凭“多一道校验”判无意义。需明确批准此构建用途，或改为只依赖版本化源码和固定构建输入 |

此前已登记的模型多层锁、SQLite 测试适配、提交前独立 validation Runtime 合并，本轮没有获得足以直接删除的新证据。SQLite 仍有真实单元测试消费者；模型锁涉及 checkpoint 与独立调用；短命 validation Runtime 服务可编辑候选，而 exact commit 验证和 activation prepare 保护不同阶段。它们不能混入无条件删除清单。

文档化的默认空 hook 也不是纯无消费者实现：它仍是命名扩展点。若要删除 `response-postprocess`，应同步将扩展方式改为插在 archive-response 后，并核对脚本编写合同；不建议为省一个空阶段重构整个 hooks 系统。

**取舍说明与建议（本次均未改变行为）**

1. **暂不可用的目标 URL 如何保留。** 例如 A 页发现 B 站链接，而 B 的 package 正在更新：当前兜底返回 True，URL 可进入正常待处理路径。
   后续调度虽会重查路由可用性，却不会自动补做这次 admission；因此不能把现状解释成已有“待准入”队列。好处是更新期间不丢发现结果，代价是可能处理本应被 B 拒绝的 URL。
   单纯把 True 改为 False 则可能永久漏掉只出现一次的链接。建议遵守已确认的 exact True 要求，删除默认放行，并明确未判断项的暂存与重试归属。
   待决定的是是否保留未判断的发现项，以及由提交任务重试还是新增明确的待准入状态；保存 identity 与获准进入 Frontier 是两件事。
   这涉及数据生命周期与调度，不能当作一行兜底删除来实施。

2. **域名插入异常是否允许在同一事务里继续。** 正常并发创建相同域名已经由 `ON CONFLICT DO NOTHING` 处理，不依赖 SAVEPOINT。
   额外保存点保护的是其他完整性异常：当前只回滚这一小段，脚本捕获错误后仍可在原事务继续工作。
   删除后，异常会使当前事务不可继续，调用方必须先回滚当前事务或阶段；此前已提交阶段不受影响。
   建议取消这项特殊恢复承诺，让异常按普通阶段失败处理，前提是接受“抓到异常也不能原地继续 SQL”。这可以删除域名层保存点，
   但 URL 与 state 共同创建的保存点负责真实原子性，仍须保留。它不是数据库约束本身的替代品。

3. **构建时是否检查 vendored Chromium 源码字节。** 构建器校验 manifest 中的 SHA-256，再从指定 C++ 文件截取定义。
   校验可发现有人改动 vendor 文件却未同步固定上游记录；它只在构建时发生，没有抓取热路径成本。
   Git 记录“本仓库是什么版本”，SHA 清单检查“这些文件是否仍等于登记的那份字节”，两者并不完全相同。
   但源码与 manifest 可同时修改，所以这也不是独立的来源认证。建议明确批准这一狭窄构建用途并保留；
   若接受只靠源码评审与版本固定，则删校验循环及清单里的逐文件 hash，仍保留上游 revision、许可证和固定构建输入。
   当前严格 hash 规则没有批准这个用途，本轮没有自行新增例外。

4. **模型锁应由谁拥有。** family、ensemble、底层模型和 calibration 的锁看似重复，但 family 锁还保证模型与校准状态、checkpoint 一致，
   部分底层对象也可独立调用。只有把所有读写和序列化统一到一个 owner，才能删除内层锁且不暴露半更新状态。
   建议先确定“底层对象只允许 owner 调用”是否成为合同，再验证并发预测、训练和 checkpoint；现有证据不足以直接去锁。

5. **SQLite 是测试便利还是必须去掉的第二数据库分支。** 产品只支持 PostgreSQL；目前部分单元 fixture 仍使用 SQLite，ORM 的部分索引条件等确有测试消费者。
   保留它能让局部测试无需 PostgreSQL，但无法代表真实数据库语义；删除它能减少第二套适配，但应把约束、事务、JSON 等测试迁到隔离 PostgreSQL，
   纯业务测试改用小型 fake。建议最终移除 SQLite 适配，作为一次测试分层调整完成，而不是只删 ORM 参数使测试失真。

6. **候选预验证是否共用 serve Runtime。** 提交前 `--validate` 面向仍可编辑的目录，当前短命 Runtime 随 authoring turn 清理；
   提交后验证面对 exact commit，activation prepare 又在发布事务执行，它们保护不同阶段。
   共用 serve 可能减少冷启动与资源初始化，但需要新增候选目录传递、隔离生命周期、取消及并发调度设计，且改变环境边界。
   建议保留独立预验证；只有实际测量确认启动成本值得，才比较统一资源方案。不能把合并 Runtime 等同于删除验证阶段。

7. **默认空 hook 是否作为公开扩展点保留。** `response-postprocess` 默认不处理正文，但脚本可用它定位扩展操作。
   删除后可以要求在 `archive-response` 后插入自定义 hook；若脚本曾替换该命名 hook，则编写方式和合同都要同步修改。
   建议保留现有命名点：收益主要是少一个空调用，尚不足以支持扩大到 hooks 系统重构。若目标是减少公开概念，可以另行统一扩展约定后删除。

**应保留的验证与流程**

- HTTP/LLM/配置/公开 SDK 输入、外部 checkpoint/artifact/candidate 的实际边界验证；内部已经成立的同一事实直接复用。
- PK/UNIQUE/FK、URL digest 碰撞复核、Capture graph 与正文完整性、公开 ID 无损表示，以及真正跨时间点的 CAS。
- exact candidate/review/activation 身份、发布 currentness、取消与进程树清理、COMMIT 不确定结果确认、失败独立结算和至少一次执行。
- 可编辑目录预验证、提交后的 exact commit validation、activation prepare；candidate frontend 检查与 activation 的文件物化各自有作用。
- 所有模式共用 fast feedback、在线 Learning、Template Tree、真实评估和 rollout Gate。当前复杂度不是删除已确认功能的理由。
- 每轮重新初始化、完整 LLM 配置 API 导出恢复读回、冻结输入及当轮原则逐项验收；GLOBAL_NOTES 整份审核、删除理由归档和合格经验继承。
- 平台表保护继续由 ORM metadata 与迁移表名注入 prompt；不新增手写清单、SQL 权限拦截或运行时 schema 巡检。

**实施顺序与验证重点**

先处理第 1–4 项，使实验默认行为与证据可解释。再做第 5、8–11、14、16、17 的直接删除，连同只保护死分支的镜像测试。然后做 HTTP、词表、Review 查询、标签和前端成功回执的局部优化；最后整理 G2 内部处理、历史工具和当前文档。

验收应验证真实差异：冻结摘要不再误判、checkout 变化不阻断冻结执行、用户配置原样恢复、假源码不能获得功能合格结论；RPC 异常仍能传回；HTTP 早期准入保留且对象构造减少；词表特征与 Unicode 行为一致；Review 查询减少且过期标签仍被 CAS 拒绝；Capture ID 边界一致；详情读取失败不再覆盖成功采集回执；G2 外部篡改和 oracle 不一致仍失败。

初次审计使用全仓引用、调用链与现行合同交叉核对，并运行上述小型内存/MockTransport 探针。当时报告 59 个本地引用均有效，文档路径与结构检查 4 项通过；未调用真实模型、访问站点、写数据库或进行负载压测。局部计数不作为端到端性能改善结论，历史报告的测试通过数字不作为本次实施结果。

**2026-10-28 实施记录**

本次按用户选择完成第 5–20 项；第 1–4 项实验流程与以上取舍项保持原行为。已存在的工作树修改单独保留，
实施前文件副本位于 `/tmp/aichiver-simplify-20261028-h11nyc3l`，用于区分本次差异。

- RPC 直接编码发送；删除无消费者 state、全局 anchor 统计、`value_range` 同义项、AtomicKeywordMatcher 包装及局部 MemoryError 吞异常。
- HTTP 在首次构造时携带分类，拒绝准入复用前缀响应；公开响应边界与提前准入保持。CaptureRef 使用 canonical ID parser，统一 BIGINT 上限。
- 冻结词表直接使用规范化匹配内核；Review 每项 latest Capture/graph 读取由两条查询改为一条，保留损坏证据处理、提交锁与 Capture CAS。
- 标签删去中间重复证据检查、恒等日志结果与空原因；provider 明确声明并发接口。没有 provider 时仍可在线学习，只结束标签派发循环。
- 手动 Capture 直接消费完成时间与 URL 回执；删除强制详情 GET、无消费者 `fallback_categories` 响应字段和源码字符串类伪测试，补充实际前端请求行为覆盖。
- G2 只在输入边界冻结事实，内部 oracle 投影复用不可变结构；外部 artifact、独立 oracle 比较与 Gate 保持。
- 三份旧 r03 工具移入 historical_scripts；两份逐字不变，periodic 工具仅调整导入与父目录层级。当前 evaluator 只读 report 的 candidate_root，缺失时不猜路径。
- 更新 README、架构、Runtime、需求与现状文档，修正并发、阶段事务、取消/drain 描述；初始化 Learning 模式引用 policy，运行状态由 API 查询。

本次没有 schema 变更、应用库操作、真实模型调用、站点抓取或负载压测；PostgreSQL 验证仅使用可丢弃的隔离测试数据库。

小型探针确认：MockTransport 下 HTTP 无准入回调/准入通过/准入拒绝的响应构造分别从 2/4/5 次降为 1/2/2 次；
ShadowCaseEvent 四个结构字段由构造时冻结 8 次降为 4 次，内部投影由 6 次降为 0 次。
8 份多语言页面的完整特征投影与实施前副本逐值一致；冻结词的每页规范化由 3–4 次降为 0–1 次，剩余一次来自首次模式分类缓存。
这些只说明相应路径减少重复工作，不代表端到端吞吐测量。

验证记录：

- 单元/合同完整运行共 3,487 项：首轮 3,382 passed，85 failed、20 errors 均集中于 G2 旧测试配置缺失四个现行必填 admission 阈值。
  fixture 已按当前 policy 补齐 resource/attachment 字段，原 page admission 与 fast-feedback 场景不变；未放宽生产配置验证。
  修正后完整 G2 集合 **323 passed**，覆盖首轮全部失败与错误；其余单元/合同首轮通过，不把重叠定向测试相加。
- 隔离 PostgreSQL Review/Stream 14 项，归档读取、阶段提交、并发 RPC、URL/归档行为与 Capture 请求 102 项，合计 116 项通过。
- 前端 20 文件、86 项测试通过，生产构建通过；实验/API/execution 定向 82 项通过。与完整单元/合同重叠的定向结果不累加。
- 本次变更 Python 的 Ruff F 与范围 `git diff --check` 通过；六份更新文档的 168 个本地链接有效，标题锚点复核通过。
  三份历史工具与实施前副本核对符合上述迁移范围。
