# 项目代码与流程精简审查

2026-10-18，基于当前工作树，包括尚未提交的第六轮精简及流式学习改造。初版为只读审查；随后用户确认“都按照你的建议执行修改”。
下列 1–16 项及两处小清理均已实施，产品决定见下表，回归结果见文末。各问题的行号、探针和现状描述保留审查时的依据，
不表示这些旧实现仍存在；本轮未修改数据库 schema 或重写既有实验结论。

当前值得优先精简的部分集中在：旧学习算法留下的数据链、内部结果重复自证、同一输入重复解析，以及 workflow 的重复结算和轮询。没有找到可以在现行需求不变的情况下整块删除的 Runtime、归档、Learning 或 Template Tree 主能力。下面列出 15 项可实施的精简与优化、1 项次优先级优化，以及 3 项产品取舍。

**项目目的与代码结构**

项目有三条主线：显式保存网页并离线使用；持续发现和调度主题相关 URL；用 LLM 生成、修复、验证和发布完整站点 package。平台管理资源、事务、调度与发布事实，站点业务由可信 package 编排。

| 代码位置 | 实际责任 | 主要调用关系 |
|---|---|---|
| `app.py`、`application/`、`api/`、`cli/` | 单进程资源组装、在线入口、运维和只读展示 | 在线 CLI → HTTP API → 共用 AppResources |
| `packages/` | FIFO 调用、常驻 Cell、RPC、调用事务、源码与 frontend 发布 | Runtime → Cell/router → SDK RPC → 宿主本次调用资源 |
| `archive/`、`db/`、`infra/` | Capture/Artifact、数据库事实、文件与网络资源 | package 显式 archive → CaptureWriter；replay 从已保存事实读回 |
| `crawl/`、`learning/` | frontier、periodic、学习编排与纯算法 | ID/fast 单队列 → package → 提交后调度结算与学习 |
| `authoring/` | CLI 模型回合、候选、任务状态与人工审核 | 生成 → 候选预验证 → exact commit 验证 → 审核 → activation prepare |
| `site_package_sdk/` | 统一公开接口、默认 hooks、Template Tree | 无 ctx 模块函数；纯计算留在脚本进程 |
| `frontend/`、`benchmarks/g2/`、`local_experiments/site_ai/` | 运维 UI、离线评估、真实模型实验 | 与生产执行及其证据分别维护 |

当前 `src/aichiver` 有 255 个 Python 文件、31,874 行；`src/site_package_sdk` 有 51 个文件、12,313 行，其中 Template Tree 为 10,732 行。行数只说明审查范围，不能证明某项能力应当删除。测试、生成 package 和实验产物未计入这组生产代码数字。

判断依据依次为 [AGENTS.md](../AGENTS.md)、[需求](requirements-and-framework.md)、[架构](architecture.md)、[持久化原则](persistence-principles.md)。上一轮已删除的 schema 漂移审计、完整 stdout/events 驻留、旧 replay 后备、孤儿字段等不重复列为待办；当前源码分页已经有 LRU，也不能再称为每翻页重新计算整个 diff。

**可以直接精简或在现行需求内优化的项目**

1. **删除生产 one-hop 已无人消费的预测补齐数据链及其过时一致性门。**

   [context/urls.py](../src/aichiver/packages/context/urls.py) 第 747–848 行仍计算全部子页预测排名、dominance、冻结预测 Top-K 和 selected index；[discovery_feedback.py](../src/aichiver/crawl/learning/discovery_feedback.py) 与 [fast_feedback.py](../src/aichiver/crawl/frontier/fast_feedback.py) 保存这些字段，[learning/runtime.py](../src/aichiver/crawl/learning/runtime.py) 第 403–406 行继续复制。

   当前 one-hop 结算只使用真实观测、`exact_after_selected`、trust 和被服务的 expansion prediction，不消费 `frozen_child_values`、parent-frame 的 `selected_index`、`selected_was_prediction_top1`、`top_dominance`。可连同仅服务这些字段的计算与参数一起删除。注意 discovery 返回给调用者的选中项索引仍有用途，不能按字段同名一并删除。

   `urls.py` 第 306、722–743 行要求整批子页预测具有相同 lineage、schema、calibration 和 update counter，这曾服务预测补齐。现在它可能因分批预测期间的正常模型更新而丢弃选中样本的反馈。应改为只要求实际消费的选中样本满足自身合同。保留 X/p 配对、模型代际和陈旧度检查、真实观测 Top-K、complete/exact 判定。G2 的旧 weak-top1 是独立离线对照，不随生产残留删除。

2. **删除只有测试在调用的旧挖词解析器。**

   [document_text.py](../src/aichiver/extract/document_text.py) 第 50 行 `mining_readable_text()` 已没有生产、脚本、benchmark 或实验控制器消费者。其 `_decode_response_text`、`_normalize_lines`、`_MiningHtmlTextParser`、专用常量和 imports 可随之移除。当前有效的 `decode_artifact_document()` 和 `looks_like_challenge()` 仍被 review/default hooks 使用，应保留。

   [lexical.py](../src/aichiver/extract/primitives/lexical.py) 第 352 行 `any_terms_match()` 全仓只有定义和 `__all__`，也可删除。这些是内部无消费者 helper，不是删除 SDK 的多语词法能力。旧解析器的专属测试随代码删除；共享解码和 challenge 行为的测试继续保留。

3. **删除链接特征 DTO 对唯一构造器输出的重复自证。**

   [link_features.py](../src/aichiver/learning/discovery/link_features.py) 第 164–169 行已经按 namespace 预算构建合法整数集合并排序。紧接着 `LinkFeatureVector.__post_init__` 第 69–82 行又 `set → sorted`，重复检查默认 schema、数量、类型和整数范围。当前 `src` 与 benchmark 只有这一处真实构造入口。

   可以删除这层内部输出自证，保留外来特征进入模型时的边界检查及 feature-key 编码约束。第 122、125、134、158 行对 Protocol 和真实 evidence 都具有的属性使用 `getattr(..., None)`，也可改为直接访问；这能让实际编程错误直接暴露，减少无根据的缺字段后备。

4. **合并 Template Tree 对同一候选和同一输入的重复认证、解析。**

   [hybrid_refinement.py](../src/site_package_sdk/template_tree/induce/hybrid_refinement.py) 的 `_hybrid_keyed_rows_template()` 在第 568 行完成 round-trip 认证，仅成功才返回；调用者在第 287–288 行重新 tokenize 相同 samples，再次认证未修改的 candidate。第 389–395 行的 local-template 路径也会重复认证这一结果。

   同一 contextual-keyed 路径还在第 279 → 559 → 576 行三次计算相同 `variants`。5 样本探针观察到 15 次 keyed-row 整页扫描；复用结果后只需 5 次。单方向的 6 次认证中只有 5 组不同 candidate/page bytes，重复调用正是 568 → 288。另一个确定重复是第 216 行全量组合失败后，第 235 行又从同一全量组合开始认证；失败分支可以直接进入分半。

   建议在调用栈内传递已计算的 variants，并沿用 helper 已完成的认证，不增加跨轮缓存。保留修改后的候选、不同组合、raw template 与 serialized codec、最终整页无损认证。历史第五轮提出过该方向，本次把可删除的具体调用和计数证据补齐。

5. **取消活跃 authoring job 只做一次终结结算。**

   [jobs.py](../src/aichiver/authoring/jobs.py) 第 108–110 行在 worker 退出时执行 `finish / cleanup / release_drain`；`cancel()` 第 344–346 行等待退出后又调用第 349–351 行的同一组操作。双线程 fake Store 探针确认三者各执行 2 次。真实清理包括数据库查询、Git refs、frontend revision 和 workspace 处理。

   明确活跃 worker 为终结 owner，cancel 等待后取得终态；未运行任务保留直接终结路径。首次结算异常、COMMIT acknowledgement 不确定、清理失败仍必须可恢复，因此不能只删第二次调用而不处理第一次失败的返回语义。

6. **稳定 awaiting_review job 不必每秒重新进入推进流程。**

   [coordinator.py](../src/aichiver/crawl/coordinator.py) 默认每秒 reconcile；[jobs.py](../src/aichiver/authoring/jobs.py) 第 386–400 行每次查询 unfinished jobs，再把全部 ID 和 `_drains` 送进 `run_once`。第 120–132 行又查一次 job，发现 awaiting_review 后只确认 drain。

   3 个 drain 已持有的待审核任务，连续 2 轮仍发生 4 次集合读取和 6 次 job 点读。可以用本轮已读 snapshot 恢复缺失 drain，稳定待审核项不再逐个推进。保留启动恢复、runnable jobs、cancelled pending，以及 COMMIT 不确定时对 drain 终态的确认。这也是历史已提出但当前仍存在的项。

7. **源码分页只校验新响应一次，不重新编码所有已加载正文。**

   [pages.ts](../frontend/src/features/site_ai/pages.ts) 第 118–145 行每次 merge 都对所有页执行 `TextEncoder.encode()` 或 `atob()`；[JobReview.tsx](../frontend/src/features/site_ai/components/JobReview.tsx) 追加页面后重新 merge。实际函数探针连续追加 3 页、每页 64 bytes，共编码 6 次、384 bytes，而新正文总计 192 bytes。页数增加时，重复校验的累计正文处理量呈二次增长。

   将单页字节形状检查移到取得响应的入口；merge 保留 revision、页连续性、总长度等跨页检查。第 244–249 行由 `contentBytes` 推导了 `has_more / next_offset`，第 38–42 行又把三者同时作为完成条件，亦可收敛为一个内部完整性事实。这里的“前端”是运维控制台源码/diff 页，不是生成 package 的 frontend 或归档网页；Accept 的交互取舍另见下表。

8. **disabled 和 shadow 模式不创建闲置在线学习线程。**

   [app.py](../src/aichiver/app.py) 第 222 行无条件创建 `FastFeedbackLearner`；[stream.py](../src/aichiver/crawl/learning/stream.py) 第 74、80 行读取 sampling checkpoint 并启动线程。但第 84、120 行的观察入口在非 updates 模式立即返回，关闭时第 240 行仍写 checkpoint。

   小探针确认 disabled learner 的线程存活；没有任何输入，close 仍创建包含三个零值的 `sampling.json`。按 `learning.mode.updates` 组装这条学习支路即可省去线程、队列和文件生命周期。关键词快照、shadow 预测、人工审核 provider 和所有模式共用的 fast 抓取继续保留。

9. **启动只恢复一次词典 checkpoint。**

   [keyword_matcher.py](../src/aichiver/crawl/learning/keyword_matcher.py) 第 58–59 行构造器已在文件存在时调用 `refresh()`；[app.py](../src/aichiver/app.py) 第 163 行又调用一次。每次都会读取 JSON、验证并重建完整词典、发布快照。按这段启动顺序执行的小探针中，`StreamingLexicon.from_payload` 调用了 2 次。

   删除 app 的第二次 refresh，让构造器拥有恢复职责。外部文件的格式、容量和 topic/policy 绑定校验只需在实际读取边界完成一次，不能整体删除。

10. **人工标签不再构造随后丢弃的证据摘录。**

    [providers.py](../src/aichiver/crawl/learning/providers.py) 第 168–197 行对 readable text 做 split/join、截断，空正文还构造 DOM JSON fallback。当前 [review.py](../src/aichiver/crawl/learning/review.py) 第 314–368 行持久化和在线消费路径均不读取 `decision.evidence`，全量生产源码也没有该属性的消费者。

    删除人工标签的摘录和 fallback 构造，保留提交 Capture 身份、足够证据判定与 CAS。`PageLabelRequest.evidence_complete` 的三个生产构造点也全部传 True，可一并收缩内部请求合同；不要误删 UI 上通过实际数据计算的 evidence 状态。LLM 证据摘录具有提示和输出约束作用，其去留是下文单独的产品取舍。

11. **特征抽取在一次 HTML 扫描内完成 region 计数。**

    [features.py](../src/aichiver/learning/topic/features.py) 第 183 行先调用 `readable_text_and_signal()` 完整解析 bounded document；第 196 → 417 行又使用 `_RegionCounter` 解析同一字符串，仅为统计 11 类 tag。小页面探针确认两种 Python HTMLParser 各 feed 一次。

    可在 [readable_text.py](../src/aichiver/extract/readable_text.py) 的第一遍扫描中顺带收集计数，删除第二个 parser。应保持现有截断和 tag 计数语义，包括跳过区域内的标签。默认 hook 的 selectolax DOM 和这里的有界可读性解析不是直接等价替代品。

12. **词学习的两遍候选扫描复用同一输入准备。**

    [streaming_lexicon.py](../src/aichiver/learning/topic/streaming_lexicon.py) 第 467、490 行两次调用 `tokenize_text(text, tracked_terms=self.anchors)`；[term_tokens.py](../src/aichiver/learning/topic/term_tokens.py) 第 208–215 行每次重新规范化相同文本和固定词，并重建 atom 表。单条普通英文观察中 `_atoms` 实测调用 2 次。

    第二遍候选扫描有作用：只统计第一遍选出的有界候选。应复用 normalized text、atoms 和 tracked terms，提供可重复迭代的惰性 occurrences，不把全部 occurrences 缓存在内存，也不改变两遍选择/统计算法及容量约束。

13. **两个新 checkpoint 写入复用现成的持久文件原语。**

    [keyword_matcher.py](../src/aichiver/crawl/learning/keyword_matcher.py) 第 137–154 行自写 temporary/fsync/replace；[stream.py](../src/aichiver/crawl/learning/stream.py) 第 202–213 行又实现一份。前者没有同步父目录，后者没有文件和父目录 fsync；两者与已存在的 [durable_fs.py](../src/aichiver/infra/durable_fs.py) `atomic_replace_bytes()` 重复且语义不一致。

    [model/checkpoint.py](../src/aichiver/learning/model/checkpoint.py) 第 82 行已经使用统一原语。两个新写入也应只负责生成 JSON bytes、创建父目录，然后调用该 helper；在成功后更新 dirty 状态。这样可以同时减少清理分支并统一持久性，不需要新文件框架、锁或 manifest。

14. **利用 Git 的变更对象减少冷 diff 的全树读取。**

    [console/service.py](../src/aichiver/packages/console/service.py) 第 154–173 行先物化两侧源码；[payloads.py](../src/aichiver/packages/console/payloads.py) 第 222–261 行遍历两棵树，读取每个文件全部 bytes 后比较，自己处理文本 diff、模式和路径转义。3 文件仅改 1 文件的探针仍完整读取 6 个文件，包括未变二进制。

    当前 LRU 已避免热缓存分页反复生成，优化目标是冷计算。可由 exact base/candidate Git OID 枚举变化 blobs，只读取变化文件并保持现有展示。直接替换成裸 `git diff` 前须核对 Git binary 判定与当前完整 UTF-8 判定的差别，保留二进制旧新大小和 mode 摘要；不需要新摘要或平行源码身份。

15. **G2 内部冻结比较使用结构比较，避免来回 JSON 编解码。**

    [experiment_replay.py](../benchmarks/g2/learning_frontier/experiment_replay.py) 第 1341–1382 行构造完整模型 snapshot 后再 `_json_clone`；[experiment_artifacts.py](../benchmarks/g2/learning_frontier/experiment_artifacts.py) 第 554 行实际以 dumps/loads 深复制。随后 [experiment.py](../benchmarks/g2/learning_frontier/experiment.py) 第 90 行、[experiment_sealed.py](../benchmarks/g2/learning_frontier/experiment_sealed.py) 和 throughput 的 `assert_frozen()` 又序列化双方进行比较。

    snapshot 应一次构造为与模型状态分离的 dict/list，再直接比较结构；文件写出、外部 artifact 读取仍做严格 JSON 编解码。保留冻结前后完整状态比较、非有限数值拒绝、train/validation 隔离、外部 artifact 重建核对及 sealed/Gate 规则。不能把内部表示转换冗余推导为整个评估流程多余。

**次优先级优化与小清理**

16. **Git commit 导出可以流式处理 tar。**

    [source/repository.py](../src/aichiver/packages/source/repository.py) 第 101、104、127–134 行通过 `subprocess.run(capture_output=True)` 把完整 tar 放进内存，再包装 BytesIO 解包。带 frontend 静态资源的 package 会让宿主保留整份导出数据。

    可改成流式 tar reader 或临时文件，继续检查 Git 退出状态并沿用 staging、只读权限和原子发布。这是确定存在的全量缓冲；当前没有代表性内存测量，不承诺加速比例，优先级低于已实测的重复工作。

两处可顺手删除的小分支：[package_render.py](../src/aichiver/api/package_render.py) 第 66、70 行两个 except 生成完全相同的 503；`hybrid_refinement.py` 第 52、183 行 `_HYBRID_KEYED_ROW_CANDIDATE_LIMIT = 1` 仅充当恒真开关。这些不值得单独发起架构改造。

**已确认并实施的产品决定**

| 功能 | 审查时的效果 | 已实施行为 | 保留边界 |
|---|---|---|---|
| 完整 diff 加载后才能 Accept | 收齐内容不能证明用户已阅读 | [JobReview](../frontend/src/features/site_ai/components/JobReview.tsx) 允许部分加载时接受，显示未加载大小；尚未取得首页时也有提示 | 原发布确认、读取错误展示、exact commit/epoch 与发布验证继续保留；未新增按文件签核流程 |
| 二进制文件 base64 正文浏览 | 仅展示编码串 | [源码接口](../src/aichiver/packages/console/payloads.py) 和 [FileBrowser](../frontend/src/features/site_ai/components/FileBrowser.tsx) 只返回/展示路径、大小、执行位与 revision 等元信息 | 二进制资产仍存储和发布；diff 仍显示旧新大小及 mode，未新增预览或下载功能 |
| LLM 标签 evidence excerpts | 不持久化，但约束模型输出 | [provider](../src/aichiver/crawl/learning/providers.py) 继续要求非 abstain 输出提供摘录；只删除无人消费的人工标签摘录 | 本轮未进行付费模型质量对比，也未据此宣称标注质量改善 |

此前 [第五轮审查](2026-10-11-fifth-simplification-audit.md) 中，Artifact key 锁后仍保留 `add_or_get_on_conflict()` 的取舍尚有独立前提：是否继续支持 package 绕过 managed writer 直接插入 Artifact 时的竞争恢复。本次不把它重新归类为可直接删除，也不推翻已有决定。

**应保留的验证及防御边界**

- 提交前 `--validate` 及其短命独立资源、提交后的 exact-commit validation、activation prepare 对应不同源码状态和事务效果。统一预验证宿主是待比较的架构调整，不属于本次直接删除项。
- 数据库 PK/UNIQUE/FK、URL digest 碰撞复核、Capture graph/正文完整性、标签与模型代际 CAS、COMMIT 不确定结果确认、取消监督、资源回收和 SAVEPOINT 均有明确保护对象。
- 脚本可信并不意味着无需发现程序错误或判断事务结果。RPC 当前调用令牌保护调用归属；origin 检查保护浏览器访问边界；这些不属于对可信 package 新增安全沙箱。
- 默认 hook 中的内存特征与 COMMIT 后准确 Capture 的特征不一定相同：package 可转换归档 bytes，词典也可变化。不能无条件删掉 stream 的已提交证据读取。
- Learning 当前 disabled 不构成删除 Learning、fast feedback、自动词、人工审核、G2 对照或 Gate A–E 的理由。Template Tree 的最终无损认证、默认 hooks、periodic 和可用 frontend 也属于现行需求。
- 平台表保护继续根据 ORM metadata 与迁移表生成 prompt，不增加手写表名清单、SQL 拦截或运行时 schema 巡检。脚本设计原则继续由 [唯一文档](../scripts/site_packages/knowledge/script-design-principles.md) 全文注入，冻结实验按当轮同一版本验收。

**实施与验收边界**

第 1–16 项均已完成。第 16 项采用临时文件承接 Git archive，再流式解包，没有新增常驻缓存或导出身份。
冷 diff 比较 exact Git 源码：符号链接展示目标路径，gitlink 展示 `Subproject commit <oid>` 而不读取外部对象；
不再展示 `export-subst` 产生的派生变化，`export-ignore` 文件的真实源码改动仍可见。源码浏览与执行继续使用 commit 导出目录。
G2 内部直接构造分离的 JSON 形状容器，比较仍区分 `True`、`1`、`1.0` 和正负零，拒绝非有限值；外部 artifact 编解码与重建核对保留。
取消由活跃 worker 结算一次，等待方只在结算或清理失败时补偿；COMMIT ACK 丢失和启动 drain 恢复继续覆盖。

验收应保护真实行为：选中样本和 grounded one-hop 输出；取消后资源全部清理、旧 current 恢复及失败可重试；同 commit 分页连续和陈旧审核拒绝；Template Tree 修改前后无损往返；多语词法与 bounded 特征一致；checkpoint 恢复；G2 冻结和外部篡改拒绝。删除专门构造不可能内部状态的镜像测试，保留这些行为测试。模块 import 可达性也不能证明模块内每个函数都存在消费者，第 2 项正是现有可达性测试无法识别的残留。

**审查阶段证据**

审查覆盖生产源码调用链、前端、脚本入口、测试、G2 和现行/历史合同。小型探针使用系统依赖、现有小样本、临时目录或进程内 fake/计数包装，没有真实数据库写入、LLM 调用、站点抓取或负载压测。临时探针输出支持调用次数结论，不代表端到端性能改善。

现有定向测试通过：

```bash
rtk proxy python3 -m pytest \
  tests/unit/extract/test_document_text.py \
  tests/unit/authoring/jobs/test_service.py \
  tests/contract/test_production_reachability.py
```

结果为 **58 passed**；新增文档的路径与仓库文档检查另有 **4 passed**，合计 62 项定向检查通过。这些是修改前的审查辅助验证，不计入实施后的回归结果。

**实施后验证**

HTML 特征提取的 12 组修改前快照与修改后完整结果相等，另用 250 个混合/畸形小型 HTML 输入对照原区域计数，全部一致。
Template Tree 的 5 样本 contextual-keyed 探针由 15 次整页扫描减为 5 次，最终无损认证通过。
这些只证明重复工作减少与所测语义保持，不构成代表性吞吐、内存或真实模型质量结论。

最终源码静止后执行的回归结果如下；各轮定向重跑不重复累加：

| 验证范围 | 结果 |
|---|---:|
| `rtk proxy python3 -m pytest tests/unit tests/contract`，含 G2 冻结、外部 artifact 和文档合同 | 2,728 passed |
| 隔离 PostgreSQL：packages API | 52 passed |
| 隔离 PostgreSQL：URL、stream 与 disabled/shadow/training 应用组装 | 30 passed |
| 隔离 PostgreSQL：authoring、package frontend、人工审核、frontier 学习组合 | 31 passed |
| 前端全部测试 | 68 passed |
| TypeScript / Vite build、`git diff --check` | 通过 |

集成测试合计 113 项，仅使用 fixture 创建并清理的 `wa_test_<uuid>` 数据库，未修改应用数据库。
首次全量暴露一条本轮基线既有的陈旧 prompt 测试：它要求提示包含 packfile 根目录变量，但当前提示通过 evidence tool export
读取正文。测试已改为核对真实 export 入口；环境注入与 GET/POST 原始正文导出、损坏拒绝另有集成覆盖。
冷 diff 复核发现的 gitlink 外部对象读取问题也已修复，真实 Git 用例覆盖增、改、删及空树比较。

本轮未变更平台 schema、运行真实 LLM/site 实验或进行极限负载测试；既有实验原则与结果均保持原版本。
修改留在工作树，未提交 Git；本轮差异以开始实施时的文件快照为基准，未将此前已有改动计作本轮成果。
