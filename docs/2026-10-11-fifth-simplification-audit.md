# 第五轮代码与流程精简审计（2026-10-11）

本文保留实施前的审计结论与当时的行号。基线是当时的工作树，包含此前尚未提交的重构；不能用 Git 基线中的旧文件判断当前冗余。用户随后授权修改与验证，执行结果见[第五轮实施记录](2026-10-12-fifth-simplification-results.md)。

结论：目前最值得清理的是**内部对象反复证明自身正确、同一输入重复计算，以及没有消费者的字段和扩展参数**。单一资源 owner、可信 Package、单队列 frontier 等主干已经相当明确，继续增加通用框架没有必要。

本报告依据[需求总览](requirements-and-framework.md)、[明确决策](review-decisions.md)和[第四轮已确认决定](2026-10-10-fourth-simplification-audit-and-decisions.md)。尤其第四轮第 3 节已经要求删除内部值对象、构造参数、宿主自身返回值、测试替身鸭子类型和写后自证的校验；下文多项是这一决定尚未清理到的残留。

## 1. 项目目的、结构与不可误删的需求

项目有三条相互连接的主线：显式抓取和离线存档；URL 发现、调度与主题学习；LLM 生成站点 Package，经 exact commit 验证和人工审核后发布。

| 代码位置 | 当前职责与关键流程 |
| --- | --- |
| [app.py](../src/aichiver/app.py)、[api](../src/aichiver/api)、[cli](../src/aichiver/cli) | 单 worker `serve`，由 `AppResources` 统一组装和持有运行资源，HTTP/CLI 提供操作入口 |
| [packages](../src/aichiver/packages)、[site_package_sdk](../src/site_package_sdk) | 每个 Package 的常驻 Cell、FIFO 调用、跨 Package 并行、空闲 LRU；可信代码通过无 ctx SDK 和 Pipe RPC 使用宿主能力 |
| [capture](../src/aichiver/capture)、[archive](../src/aichiver/archive)、[db](../src/aichiver/db) | 获取响应、显式持久化 Capture/Artifact、关联查询与离线回放；回放缺失不能触发联网补抓 |
| [crawl/frontier](../src/aichiver/crawl/frontier)、[crawl/periodic](../src/aichiver/crawl/periodic) | 单 deque、fixed-tail adaptive ID sweep、fast feedback、周期任务及调用后的调度结算 |
| [learning](../src/aichiver/learning)、[crawl/learning](../src/aichiver/crawl/learning) | 页面/链接特征、三个在线模型、关键词与候选词、人工/LLM 标注、checkpoint 和学习 owner |
| [authoring](../src/aichiver/authoring) | Codex/Claude CLI 生成完整源码，Git 固定候选版本，验证、人工审阅、drain、prepare 与原子发布 |
| [frontend/src](../frontend/src) | Overview、Archive、Crawl、Site AI、Review 五类操作界面 |

当前目录规模：`src` 有 312 个 Python 文件、44,860 行；`tests` 有 277 个 Python 文件、56,764 行；`frontend/src` 有 72 个 TS/TSX 文件、5,265 行，包含同目录前端测试；`benchmarks` 有 25 个 Python 文件、17,058 行。统计通过 `rg --files` 获取，不把忽略的实验快照算入生产代码。行数只用于判断投入位置，不能直接证明冗余。

以下需求已有明确依据，应作为精简后的行为约束：

- Learning、Template Tree、G2 benchmark、deep schema 检查、独立 `apex_blacklist` 均已确认保留。Learning 当前关闭，是实际 Gate A–E 证据尚未齐备，不能据此归为死代码。
- Live 调用正常返回后提交 Package 事务，调用处另行结算调度，允许至少一次执行；验证 prepare/trial 回滚；activation 的 prepare 和发布事实同一事务提交。
- Package 0 使用部署源码；非零 Package 的 current 由数据库中的 Git OID 决定；发布需要人工接受确切候选版本。
- URL 碰撞比较、Capture graph、内容完整性、fetch-failure baseline CAS、取消/清理、独立浏览器 origin 等均有实际业务作用。

## 2. 三处小输入验证

这些是调用次数实验，不是吞吐量测试，也不表示整机性能会按相同比例提升。

| 路径 | 输入 | 当前观察 | 精简方向 |
| --- | --- | --- | --- |
| 候选词分词 | 504 字符英文，产生 200 个 occurrence | `_normalize` 调用 201 次 | 临时跳过两个内部结果类的 `__post_init__` 后为 1 次，样本的 `(term, end_unit)` 序列完全相同 |
| 三成员模型预测 | 12 个有效页面特征，一次 `predict` | `decode_feature_key` 共调用 84 次 | 每个特征先做一次合法性解码，再被每个成员各解码两次；应共享一次解码后的分组 |
| Template Tree 残差统计 | 2 条残差，一次 `residual_quality` | `validate_residual` 调用 6 次 | 同一输入和其已知子集反复验证，应入口验证后直接聚合 |

探针只在独立 Python 进程内临时替换函数计数，没有改仓库源码，没有访问数据库、网络或 LLM；设置了时间和内存上限。分词样本的等价结果不替代 Unicode 等完整行为回归。

## 3. 可以按现有需求直接精简的部分

### S01：分词器为每个自己生成的 occurrence 再做规范化

位置：[term_tokens.py](../src/aichiver/learning/topic/term_tokens.py)，`TermOccurrence.__post_init__` 第 58 行、`TokenizedText.__post_init__` 第 74 行、`_validate_term` 第 105 行、`_occurrences` 第 165 行。

`tokenize_text` 已经规范化全文；`_occurrences` 从该文本生成有序且受长度限制的候选。但每构造一个 `TermOccurrence`，又检查类型、长度、UTF-8 字节数、规范化和换行；外层 `TokenizedText` 再包一层生成器，逐项检查对象类型、边界和排序。直接成本就是前述 201 次规范化。

建议删除自生成结果的这些验证，保留生成算法中的 Unicode、词边界、实际长度限制、排序与惰性消费语义。`TokenizationParameters` 的规则若来自配置，应在配置入口检查一次；内部默认构造无需重复检查。

当时 `term_mining.py` 第 105 行 `observe_terms` 与 tokenizer 第 207 行 `_tracked_vocabulary` 还重复处理 tracked vocabulary。2026-10-17 该 SQL 统计路径已由 [streaming_lexicon.py](../src/aichiver/learning/topic/streaming_lexicon.py) 的纯流式词池替代；此处保留为历史审计记录。

### S02：模型对相同特征重复解码，并校验自身常量

位置：[schemas.py](../src/aichiver/learning/model/schemas.py) 第 67、132 行，[ftrl.py](../src/aichiver/learning/model/ftrl.py) 第 213、231 行，[ensemble.py](../src/aichiver/learning/model/ensemble.py) 的 `_predict_unlocked`。

`_unique_indices` 通过 `accepts_index` 解码一次；每个成员的 `_feature_support` 调用 `support_channel_name`，后者先解码，再经 `page_feature_channel` / `feature_namespace` 解码一次。默认三个成员，因此 12 个特征产生 `12 × (1 + 3 × 2) = 84` 次解码。

建议在一次预测的入口完成去重、必要的 family 识别和 channel 分组，成员直接利用同一分组查询自己的 observation。无须引入全局缓存，也无须改变现行可逆特征编码。

`ExtractorFeatureSchema.__post_init__` 还用约 37 行验证本模块创建的固定 schema；`payload()` 每次递归检查和排序自己的 JSON 数据。可以直接构造标准化 schema 数据，删除内部常量的运行时自证。checkpoint 反序列化时对存储内容、版本和 family 的核验仍应集中保留，不能连带删除。

### S03：Template Tree 残差统计重复遍历、重复验证

位置：[residual.py](../src/site_package_sdk/template_tree/residual.py) 第 168、173、186 行。

`residual_quality` 先验证完整列表，随后为 declared/unexplained 两组各调用验证型统计函数，最后又对完整列表计算 replaced bytes，合计六次残差验证，还多次构造中间列表。

建议保留残差进入算法时的一次检查，在统计内部一次累计 count、inserted bytes 和 replaced bytes。可直接使用私有纯统计函数或局部循环，不必新增一套“已验证对象”框架。

第 153 行 `_validate_residual_outside_masks` 对所有 op 和 mask 做双重循环；第 109 行 `_segment_round_trip_equal` 为每个 segment 重新扫描全部 op。在已有排序与不重叠前提下，可使用线性游标遍历。必须保留 mask 边界、重叠、无损 round-trip 和 drift 的真实语义。

### S04：确定没有业务消费者的字段、参数和函数

| 位置 | 证据 | 建议 |
| --- | --- | --- |
| 原 `src/aichiver/authoring/inputs.py` 第 13 行 `forbidden_terms`；[factory.py](../src/aichiver/authoring/factory.py) 第 35 行 | 字段仅被组装、规范化、去重和测试，没有 Prompt 或其它业务读取者 | 删除字段、组装逻辑和专门维持该字段的测试；剩下仅承载 subject 的包装类也可合并到输入组装处 |
| [packages/context/urls.py](../src/aichiver/packages/context/urls.py) 第 116、135 行的 `source_page_score` 参数；[SDK discovery](../src/site_package_sdk/defaults/discovery.py) 第 71 行附近的包装 | 宿主 `submit_discovered_html` 接收并继续传递该值，内部算法不使用它 | 删除这一段宿主/RPC 参数。链接特征和 asset 评分使用的 source score 仍保留 |
| [lexical.py](../src/aichiver/extract/primitives/lexical.py) 第 324、330 行 | `_cluster_has_word_content`、`_compact_run` 在当前仓库无调用者 | 直接删除两个函数及随后确实无用的局部辅助定义 |

“无消费者”结论来自生产代码、测试、脚本、benchmark 和未忽略实验代码的引用检索。没有把 SDK 延迟导出的公共函数或 benchmark 在用的能力误算为死代码。

### S05：Asset 评分保留了没人使用的扩展参数与结果明细

位置：[asset_scoring.py](../src/aichiver/learning/discovery/asset_scoring.py) 第 38、55、132 行；调用者是 [discovery.py](../src/site_package_sdk/defaults/discovery.py) 的 `_asset_candidates`。

所有生产调用都省略 `estimated_bytes`，因此 `_size_penalty` 及该参数的验证只由测试触发。`AssetScore` 返回八个字段，生产只读取 `.score`；`raw_score`、各分项与 `scorer_version` 没有业务消费者。其 `__post_init__` 还重新 clamp，验证刚刚由同一函数算出的结果。

建议删掉未接入的字节估算分支，返回实际需要的分数，删除结果对象的自证和内部对象类型检查。评分公式中有用的 source、semantic、keyword、replay 和 `_TYPE_COST` 继续保留；后者仍实现现有资源类型成本，不能将“字节估算未使用”推导成“所有成本评分均可删”。

### S06：自动 authoring policy 的验证反复进入读取和计分路径

位置：[authoring/policy.py](../src/aichiver/authoring/policy.py) 第 23、31、39、57、69、128 行；HTTP 入口在 [api/authoring/policy.py](../src/aichiver/api/authoring/policy.py)。

当前链条包括：文本 parse 验证 thresholds → 值对象构造再次验证 → format 再验证 → API 序列化再次 format。每次 score 还检查两个计数器的 Python 类型和 int64 范围，threshold 查询检查内部 automatic count 的 int16 范围；按主键 1 读取后又证明 row.id 是 1。

建议在 HTTP/配置更新入口校验正权重、阈值正数且递增及数据库表示范围；从数据库读到的 threshold 文本只解析一次，内部计分直接计算。删除 ORM 字段的 `int`/`bool` 强转、内部计数器范围守卫和 singleton id 自证。当前 HTTP 模型尚未承接全部数值约束，精简时要把必要入口检查移过去，不能只删后端构造检查。

缺少 policy 单例行仍是实际配置错误，应保留；数据库整数类型也不等于自动保证所有业务上的正数约束。

### S07：用反射和兜底处理已知内部类型，既冗余又掩盖错误

| 位置 | 当前问题 | 精简方式 |
| --- | --- | --- |
| [review_payloads.py](../src/aichiver/crawl/learning/review_payloads.py) 第 16–102 行 | 参数普遍标成 `object`，对实际 `GetUrl`、`GetUrlState`、`PageFeatureExtraction` 大量 `getattr`、`int(... or 0)`、`str`、`bool`；内部字段漏接时静默变成零或空值 | 改成实际类型和直接字段访问；保留 `page_features is None`、nullable one-hop score 等真实可选值 |
| [SDK discovery.py](../src/site_package_sdk/defaults/discovery.py) 第 184 行 `_validate_submission_batch` | `urls.submit_many` 的唯一宿主实现已经创建 `UrlSubmissionResult` 列表，SDK 再查列表、长度和逐项精确类型 | 删除对宿主自身返回值的验证；不会因此删除网页 URL 或 Package admission 语义检查 |
| 同文件第 196 行 `_document_base` | 对已知 parser 对象检查 `css_first` 是否可调用、attributes 是否 dict | 使用实际 parser 类型；保留没有 `<base>`、空 href、非 HTTP scheme 等外部 HTML 分支 |
| [infra/browser.py](../src/aichiver/infra/browser.py) 第 190 行附近 | 已取得 Playwright 对象，仍反射检查 `chromium.launch` 是否存在且可调用 | 直接调用标准 API；保留启动失败、取消和资源清理 |
| [topic/features.py](../src/aichiver/learning/topic/features.py) 第 464 行 `_dom_evidence`；[model/families.py](../src/aichiver/learning/model/families.py) 第 284 行 `_calibration_reliability` | 检查自己生成的 DOM/telemetry 结构，缺字段再提供默认值 | 明确内部数据形状，直接消费；无数据分支按业务条件表达 |
| [api/package_render.py](../src/aichiver/api/package_render.py) 第 31 行；[api/authoring/notes.py](../src/aichiver/api/authoring/notes.py) 第 20 行 | 一处另行 `isinstance(Runtime)`；另一处从 workflow.generator 间接探测笔记 owner 的属性 | 使用既有 `app_resources(request)` 和它实际拥有的服务，删掉测试替身驱动的能力探测 |

### S08：Replay/Archive 层重复校验参数和验证器自己的返回值

位置：[capture_lookup/selection.py](../src/aichiver/archive/replay/capture_lookup/selection.py) 第 38、119、252 行；[queries.py](../src/aichiver/archive/replay/capture_lookup/queries.py) 的 `_candidate_ids`；[archive/queries.py](../src/aichiver/archive/queries.py) 第 97 行。

- HTTP 已约束的 limit、integer id、时间参数又在内部 selection/query 层检查；nearest 查询和 `_candidate_ids` 重复检查同一时间值。应明确入口 owner，只做一次参数检查。
- `validate_archive_selection` 检查按指定 kind/id 查询出的 selection 是否仍为同一个 kind/id；[package_render.py](../src/aichiver/api/package_render.py) 第 151 行再次做相同自证。删除这一部分，保留 Capture 是否属于请求 URL 的实际关联检查。
- `response_status` 对已经 graph 验证的状态码重新检查类型/范围，异常值静默回退 200。保留业务允许的 `None → 200` 即可；`response_content_type` 只是单字段 getter，可内联。
- [validation.py](../src/aichiver/archive/replay/capture_lookup/validation.py) 第 8 行 `capture_second` 同时接受对象或整数，但当前业务调用传的是 Capture 对象。收敛一种签名，取消 `getattr` 猜测。
- [persistence/graph.py](../src/aichiver/archive/persistence/graph.py) 第 160 行 `artifact_is_complete` 重查 ORM UUID、int、bool 类型。删除数据库已保证的类型检查，保留缺关联行、locator 指向、packfile 已写范围、URL 重建和内容语义检查。

这一组适合做“边界 → 查询 → graph → 消费者”的一次性清理。不能仅搜索 `validate` 后批量删除，graph 检查与内部类型自证的职责不同。

### S09：发布成功后多查一次数据库证明已成功

位置：[authoring/jobs.py](../src/aichiver/authoring/jobs.py) 第 235 行 `_publish`，正常分支第 296 行；[packages/runtime.py](../src/aichiver/packages/runtime.py) 第 171 行 `prepare`。

`prepare` 的正常返回合同就是执行生命周期并提交 activation 事实。发布器随后 `get_job` 再确认 `succeeded` 和同一个 commit；清理函数只需要原来已知的 job/package id，并不需要这次读回取得的新状态。

建议删除正常成功路径的 SELECT 和结果自证，继续用已知 job 信息清理。异常分支中的加锁读回必须保留：进程或确认消息失败时，数据库 COMMIT 可能已成功，不能直接当成回滚。这两条路径不能一起合并删除。

### S10：条件归档重复计算完整内容摘要，并先查 ID 再查 graph

位置：[archive/writer.py](../src/aichiver/archive/writer.py) 第 60、86、112 行；[artifacts/shared.py](../src/aichiver/archive/artifacts/shared.py) 第 12 行。

`write_if_changed` 在存在旧 Capture 时为新响应计算 content key；发现内容变化后，`store_artifact` 再对同一 body 完整计算一次。可以在本次归档调用内计算一次并传给内部存储实现，避免为了防御内部参数又重新计算验证。不要改变内容身份、去重和完整性语义。

`_latest` 先取最新 Capture ID，再按 ID 加载完整 graph。可将最新 ID 查询作为 graph 查询的子查询，减少一次数据库往返，继续走同一 graph 验证。这里未测数据库延迟，收益是确定少一次 round trip，具体时延待常规集成验证。

### S11：学习审核每读取一个页面都重新组装 Artifact storage

位置：[crawl/learning/review.py](../src/aichiver/crawl/learning/review.py) 第 556 行 `_page_features_from_state`，第 583 行调用 `build_artifact_storage()`；[local_backend.py](../src/aichiver/archive/artifacts/local_backend.py) 第 47 行在构造时执行目录创建检查。

应用已有共享 storage。当前审核/模型重建逐页重新取配置、构造 `LocalArtifactStorage` 并检查目录，重复组装还偏离 `AppResources` 单一资源 owner。

建议组装 `TopicReviewService` 时注入现有 storage，并让 API 与模型重建共用。独立 CLI 在自己的入口构造一次是合理的。这是重复构造和文件系统检查，未发现由此造成持久连接或文件句柄泄漏。

### S12：Template Tree codec 校验后继续保留内部回退

位置：[codec.py](../src/site_package_sdk/template_tree/codec.py) 第 197 行 `_validate_config` 与第 255–268 行 `_holes_config`、`_template_meta`、`_owned_attr_prefixes`。

外部 codec 配置已经验证形状，后续小函数又用 `isinstance` 和空值默认分支处理相同结构。应在解析入口产生确定形状，内部直接访问。配置缺省值仍可在入口统一填好，避免在每个消费者处重复猜测。

### S13：少量前端内部校验与重复工具函数

前端主体没有发现与后端分词、模型同等规模的冗余，优先级较低：

- [PageEvidence.tsx](../frontend/src/features/review/components/PageEvidence.tsx) 第 9 行对已声明 `KeywordMatch[]`、由自有接口返回的列表逐项做 object/term 类型过滤；`keywordDescription` 还为必需字段 `occurrences` 做 undefined 回退。可在接口边界保持单一数据合同，渲染直接使用，保留 `page_evidence === null` 的真实空状态。
- [refresh.ts](../frontend/src/shared/api/refresh.ts) 第 42 行已经约定 `recompute` 是函数或未设置，仍检查 `typeof`。可以直接使用空值合并。
- [frontier/runner.py](../src/aichiver/crawl/frontier/runner.py) 第 417 行 `_bounded_failure` 与 [periodic/runner.py](../src/aichiver/crawl/periodic/runner.py) 第 143 行 `_bounded_error` 函数体相同；[template_tree/canon.py](../src/site_package_sdk/template_tree/canon.py) 第 358 行和 [extract.py](../src/site_package_sdk/template_tree/extract.py) 第 1342 行的 tag 匹配重复。可放回现有合适的公共模块，避免为几行代码另建抽象层。

网络错误解析、Capture ID 的十进制字符串合同、空证据禁止持久化标签、固定 commit 内容不重复刷新均有实际用途，不能因含校验或分支而一并删除。

## 4. 值得优化，但应先明确行为或证明收益的部分

### C01：学习模型多层锁

[CoordinatorLearningRuntime](../src/aichiver/crawl/learning/runtime.py) 是序列化 owner，第 102 行已有 `RLock`；其下 [ModelFamily](../src/aichiver/learning/model/families.py)、[Ensemble](../src/aichiver/learning/model/ensemble.py)、[SparseFtrlModel](../src/aichiver/learning/model/ftrl.py) 又分别加锁。ensemble update 先锁所有成员，随后预测又进入成员 RLock。

生产调用链明显可以减少锁层次。建议选择 runtime/family 中实际覆盖预测、更新、reset 和 checkpoint 序列化的一层作为 owner，下面使用普通内部方法。实施时核对 checkpoint writer 与 benchmark 的独立调用方式，不能直接删光所有锁。此项是并发所有权整理，没有现成数据证明锁本身占用多少时间。

### C02：为极端浮点输入建立的模型 staged-update 机制

`ftrl.py` 的 `_PreparedUpdate`、`_prepare_update_unlocked`、`_apply_update_unlocked` 配合 ensemble 先计算所有成员再统一应用，避免数值溢出时只更新了一部分成员。当前还有对内部类型、计数、hyperparameter 和权重的重复验证。

内部构造类型自证可按 S02 删除；但完整 staged-update 是否可删除，取决于是否仍要求“任意巨大有限权重失败时，所有成员完全不变”。若只接受业务规定的有界样本权重，可在样本入口约束后简化更新路径。**实施前需确认这个失败语义，不将其混同于普通计数器溢出守卫。** sigmoid 稳定截断、checkpoint 数据有效性和真实数值稳定措施应保留。

### C03：Artifact 已持 key 锁，随后又套唯一冲突恢复

[store_artifact](../src/aichiver/archive/artifacts/shared.py) 的路径是：乐观查询 → content-key advisory transaction lock → 再查 → `add_or_get_on_conflict` SAVEPOINT。

对全部遵守相同 key 锁的 managed writer，最后一层冲突恢复重复。若所有 Artifact 写入都必须经该 helper，可改直接 add/flush 并保留数据库 UNIQUE。若可信 Package 允许绕过 helper 用 SQL 创建 Artifact 且还要求此处自动恢复竞争，则这层仍有作用。**需要先确认允许的直接写入方式。**

`CaptureWriter` 和 URL 批量写入的 SAVEPOINT 不属于同一问题：Package 可以捕获 helper 异常后继续并提交根事务，它们用于防止半个 Capture/批次留下，不能一起删。

### C04：Template Tree 候选认证重复编译与提取

[induce/certification.py](../src/site_package_sdk/template_tree/induce/certification.py) 第 40、56、77 行存在三套重叠的 compile/extract/round-trip 流程。

建议共享编译和逐页提取的公共步骤；若同一候选在同一轮再次被验证，可传递本轮结果。raw template 与序列化 codec 两侧都需验证，是实际无损合同，不能只保留其中一侧。本轮未给出相同候选跨阶段重复执行的总量，不建议据此新增跨轮缓存或删除认证关卡。

### C05：常驻运行循环中的小规模重复工作

- [jobs.py](../src/aichiver/authoring/jobs.py) 第 389 行 `reconcile` 每轮加载所有 unfinished job，包括长期等待人审的 job，再逐个进入 `run_once` 读取。可以区分恢复 drain 和推进 runnable job，减少稳定 awaiting-review 状态的反复查询；必须保留启动恢复及失败 drain 重试。尚未实测数据库 QPS，不以高负载假设为依据改造。
- [runtime.py](../src/aichiver/packages/runtime.py) 第 347 行 `_trim` 每次结算扫描全部 Package slot 数 Cell；可以先避免不可能需要淘汰的扫描。若需要维护额外计数，先衡量收益与一致性成本，不应为微优化引入第二套复杂状态。
- 同文件第 222 行 `_wait_turn` 使用 20 ms 定时唤醒；完全改通知驱动前需要连通 deadline 和外部 cancellation，不能直接无限等待。
- [frontier/runner.py](../src/aichiver/crawl/frontier/runner.py) 第 104 行 status 只需数量，却先复制 queue IDs、排序 in-flight IDs。直接由 owner 提供长度即可。

没有证据支持“空 frontier 持续大量查询数据库”的判断：现有 sweep 有最小周期和 cursor/tail 短路，不能把 coordinator 的循环间隔直接当作查询频率。

### C06：不建议在本次精简顺便更换特征表示

当前设计明确要求可逆特征键。改成字符串/tuple 可能减少编码工作，也会改变 checkpoint、模型键和诊断合同；这是单独的表示选择。S02 已能在保持现行表示的前提下删除重复解码，无需先做这一大改。

## 5. 测试与文档也在维持一部分无用合同

- [test_term_tokens.py](../tests/unit/learning/topic/test_term_tokens.py) 含较多内部结果对象的构造拒绝测试；模型测试包含 schema 常量非法值、极端权重等合同；原 `tests/unit/authoring/test_inputs.py` 继续验证没有业务消费者的 `forbidden_terms`。删除对应内部机制时应同步删改这些测试，不能为了让旧测试继续通过，把防御代码换个位置重新加回来。
- 应保留 Unicode 与词边界、正常评分/学习结果、checkpoint 损坏、无损回放、Capture 关系、并发、取消、原子提交和失败恢复测试。测试行数多于生产代码本身不是删测试的理由。
- [production reachability 测试](../tests/contract/test_production_reachability.py) 主要证明模块 import 可达，并把 SDK 公共模块视为入口；它不能证明字段、参数或每个函数都有消费者。S04 的残留正说明仍需调用链检查，无须为此再造一套复杂静态检查框架。
- [现状与债务](current-state-and-architecture-debt.md) 开头仍写核对日期 10-07、第四轮“进行中”，[第四轮报告](2026-10-10-fourth-simplification-audit-and-decisions.md) 又写已经完成；当前代码仍存在本报告列出的内部自证。执行后应以实际删除项和验证结果更新现状，避免“决定已确认”被误写成“代码已全部实现”。
- [目录说明](repository-structure.md) 第 80 行只描述 Codex adapter，而当前已有 Claude；`DirectUrls` docstring 还写 `ctx.urls`，与无 ctx SDK 不符。可以顺手纠正，不需要增加新的兼容说明。

## 6. 建议执行顺序与验收

1. **先删除确定死代码及自有返回值自证**：S04、S05、S07。每项同步移除无用测试与参数传播，保持调用链可读。
2. **收拢校验边界**：S01、S02 的内部对象检查、S06、S08、S12。外部输入和持久化内容有必要的验证只由明确入口负责。
3. **合并可测的重复工作**：S02 特征分组、S03 残差聚合、S09 成功分支读回、S10 摘要/查询、S11 storage 注入。
4. **再处理并发和失败语义**：C01；C02/C03 先确认上述取舍。C04/C05 仅在通常规模下验证收益，不做极限压测。
5. **最后同步文档与低收益重复**：S13、测试说明、现状登记。不会为了省几行新增缓存层、通用验证框架或第二个状态 owner。

完成标准应是：外部需求和正常输出不变；不再重复验证自己创建的内部值；相同输入不反复规范化、解码或计算摘要；没消费者的参数和数据结构消失；并发与事务语义有相应证据。

本轮已通过现有定向单测：`learning/topic/test_term_tokens.py`、`learning/model/test_ftrl.py`、`learning/model/test_schemas.py`、`site_package_sdk/template_tree/test_residual.py`、`authoring/test_inputs.py`、`authoring/test_policy.py`。运行使用系统依赖，并限制时间和内存；未运行极限压测。这里证明的是当前基线可运行及探针所依赖的行为，不代表精简已经实施，也不代表数据库、真实 LLM 或全项目回归已通过。
