# 2026-11-21 代码与流程精简审查

基线为当日实际工作树，包括尚未提交的新模块。本文列出 24 项有调用链或复现依据的发现。优先级按验证版本失真、阻断有效工作、污染实验证据、持续消耗资源、维护成本排序。实验里的问题只归因于对应实验入口。本文是审查记录，业务代码和历史实验结论均未改动。

## 优先修正

1. **最终验证重新提交已提交的候选。** 生成流程已创建候选 commit 并导出源码。随后创建的可写快照已经包含 Git 仓库、工作目录和 releases。预览 worker 的配置有原 OID，调用 sandbox 时却只传源码路径。sandbox 把源码复制到固定的 `candidates/0/work`，用随机 claim 再建一次无父提交，并把新 OID 写成分支内的 current。临时 Git 探针复现了相同源码得到不同 OID，以及目标工作目录原已存在时抛出 `FileExistsError`。让快照路径直接使用原 OID，保留从可编辑目录建立空库试验的能力。验收应覆盖工作流 0、非零工作流、带父提交的修复，以及恢复预览后读取的 revision。[提交点](../src/aichiver/authoring/jobs.py#L490) · [worker 参数](../src/aichiver/authoring/review_preview.py#L389) · [二次提交](../src/aichiver/authoring/testing.py#L384)

2. **真实实验恢复完整 LLM 配置后又覆盖全部 profile。** `prepare_live` 默认选择模型、effort 和超时，先 PUT/GET 核对用户原配置，再 PUT/GET 核对覆盖后的配置。探针中两个 profile 原本分别为 5400 和 900 秒，最后都变为 18000 秒，两个不同模型也被改成同一个。含不同 adapter 的合法配置还会被实验函数拒绝。普通全流程轮次应从导出原值恢复一次、读回一次，场景绑定和每个 profile 均原样保留。Sol/Terra 对照实验显式传入的模型变量可留在对照入口，证据中标明覆盖范围。[准备入口](../local_experiments/site_ai/pixiv/prepare_live.py#L89) · [实际写入](../local_experiments/site_ai/pixiv/prepare_live.py#L149) · [配置改写](../local_experiments/site_ai/llm_configuration.py#L38) · [对照入口](../local_experiments/site_ai/pixiv/parallel_rounds.py#L101)

3. **两种冻结摘要做整份字典判等，稳定轮次会被排除。** 准备阶段记录 `profile/git_head/file_count/total_bytes`，冻结宿主路径在轮末已逐文件比较 baseline 与模型源码，再记录 `file_count/total_bytes/source_root`。评价器先用字典不等取消比较资格，打分时又把字典相等列为关键条件。以文件数和字节数完全相同、变化标志为 false 的两种实际结构调用，结果为 `formal input snapshots differ`。让一处比较实际冻结内容及有意义的执行位，资格判断消费该结果及证据。缺失证据仍标记未验证。[准备摘要](../local_experiments/site_ai/pixiv/run_round.py#L529) · [轮末比较](../local_experiments/site_ai/pixiv/run_round.py#L996) · [资格判定](../local_experiments/site_ai/pixiv/evaluate_round.py#L632)

4. **冻结运行仍把之后的开发 checkout 当作提交前门禁。** 正常入口从 baseline 导入宿主和 SDK，将模型的工具及源码路径映射到冻结副本。第一次提交前，driver 却全读当前 checkout，再与 baseline 对照；有人编辑一份未参与运行的源码就会强制重新准备。轮末代码反而已经把同类差异记为观察项。冻结启动依赖应在其实际使用处核对，仍从 checkout 或系统加载的实验控制器、native 与部署输入单独说明；普通 checkout 变化退出判定可以删除。同时可省掉先为元数据读取全部字节、随即为了内容比较再读一遍的扫描。[冻结启动](../local_experiments/site_ai/serve_round.py#L13) · [模型路径](../local_experiments/site_ai/round_inputs.py#L118) · [提交前中止](../local_experiments/site_ai/pixiv/run_round.py#L1286)

5. **静态关键词得分成了真实试跑前的额外门禁。** 一份只有注释 `# title body tag author_id` 的 Python 文件，在“保存正文、标签和作者关联”上实得 5/5。评价器把这种结果与源码字节数、词表命中等合计，再用 80% 和关键项生成 `qualified`。实验 activation 默认要求该结果，通过覆盖参数才能绕过。建议删除这个分数对实验接纳的决定权。静态定位可保留作人工取证入口；以候选实际输出、数据库读回和当轮冻结原则逐项填写符合、违反、未验证或不适用。保留人工接受和 exact-commit 校验，历史报告按原基线解释。[源码取词](../local_experiments/site_ai/pixiv/evaluate_round.py#L102) · [正文打分](../local_experiments/site_ai/pixiv/evaluate_round.py#L343) · [总判定](../local_experiments/site_ai/pixiv/evaluate_round.py#L719) · [实验接纳](../local_experiments/site_ai/pixiv/activate_round.py#L127) · [冻结原则清单](../local_experiments/site_ai/principles_inventory.py#L44)

6. **实验重新拼装部署环境，遗漏了最终验证必需的快照布局。** 普通准备入口清除未列入白名单的 `AICHIVER_*`，其中包括快照根，同时将 package 目录设为新的 `package-store`。现行服务始终注入快照验证器，要求根下同一子卷中的 `postgres/`、`artifacts/`、`packages/`。即使配置里原有快照根，照这一组默认路径也无法通过检查。应让实验初始化和生产验证复用同一个部署布局，在耗时生成前确认实际可用；各轮运行数据仍须完全隔离。此项由配置与调用链核实，未启动 Btrfs 服务。[环境拼装](../local_experiments/site_ai/pixiv/prepare_live.py#L95) · [服务组装](../src/aichiver/app.py#L262) · [快照目录约定](../src/aichiver/authoring/review_snapshot.py#L30)

7. **归档列表的游标可能拒绝合法的第一页请求。** 搜索词接受 4096 字符，生成下一页时再把完整筛选写进 ASCII 转义的 JSON，Base64 后限 2048 字节。300 个“界”足以复现 `CursorError`；是否出错还取决于结果是否有下一页。保留精确绑定筛选的现行契约时，应统一编码和上限，使每个允许的筛选都能生成并读回游标。改用 UTF-8 只减少膨胀，仍须覆盖最长输入与请求传输边界；不用引入新的 hash。[Capture 列表](../src/aichiver/api/archive/history.py#L104) · [游标](../src/aichiver/api/pagination.py#L22) · [精确筛选合同测试](../tests/unit/api/test_pagination.py#L20)

## 持续执行的冗余工作

8. **一个已有人工作答的 Capture 仍可能再发起付费自动标注。** 排队后的调用前检查已查最新 Capture、学习标记和类型，却没有核对同 Capture 的人工标签。模型作答后写入端会丢弃结果。将人工标签事实并入已有的调用前读取即可省下一次调用；模型在运行期间仍可能发生人工提交，写入时的复核要保留。[派发前检查](../src/aichiver/crawl/learning/label_sampler.py#L229) · [写入裁决](../src/aichiver/crawl/learning/review.py#L347)

9. **空标注队列反复读取并发配置。** 调度线程先取并发上限，再等待队列 0.1 秒。在空闲 1.05 秒的小型计数探针中调用了 11 次并发接口；生产 provider 的缓存为 0.5 秒，过期后打开数据库会话读执行策略。让线程阻塞等待工作或停机唤醒，有待处理任务时再刷新动态并发。保留额度为零、调高额度、取消和共享并发名额的语义。[调度循环](../src/aichiver/crawl/learning/label_sampler.py#L155) · [配置缓存](../src/aichiver/crawl/learning/llm_labels.py#L168) · [配置读取](../src/aichiver/authoring/factory.py#L35)

10. **相同的零分位触发 UPDATE 并递增版本。** `current.best_parent_pct or -1` 把合法的零当作缺失。直接调用合并函数，0 与 0 得到更新字典 `{'best_parent_pct': 0}`，持久化路径还让 `score_version` 加一。显式判断 `None` 即可。验收应同时覆盖空值到零、零到零、零到正值，以及同时有其他列改善的情况。[合并](../src/aichiver/packages/context/urls.py#L469) · [版本更新](../src/aichiver/packages/context/urls.py#L276)

11. **宿主为每个链接提取了随后丢弃的证据。** 学习开启时解析器遍历相邻节点和祖先，生成上下文、容器文字、位置和 DOM 路径。宿主实际只带走 URL、种类、锚文本或资源语义文本、展示依赖标记、来源分位。让宿主只请求这些字段，公开 SDK 的完整抽取能力继续服务生成脚本。对同一组页面比较发现顺序、分类和关键词准入结果。[抽取热路径](../src/aichiver/parsing/links.py#L505) · [宿主消费](../src/aichiver/crawl/analysis/discovery.py#L92) · [公开入口](../src/site_package_sdk/__init__.py#L62)

12. **同一页面和同一 URL 重复解析。** 发现流程已构建 HTML 树，符合学习提取条件的页面又从字符串构树。可在解析输入相同且树可安全共用时复用它；超长页面仍需按学习预算截断，发现流程使用完整文档。发现的 URL 先经 `canonical_wire_url`，提交时 `url_identity` 又规范化一次。可在宿主内部传递首次得到的身份，保留坏 href 跳过、重复项次序及公开 SDK 对原始输入的处理。[页面与链接](../src/aichiver/crawl/analysis/discovery.py#L55) · [可读正文](../src/aichiver/extract/readable_text.py#L67) · [提交准备](../src/aichiver/packages/context/urls.py#L521)

13. **会话列表为每行加载详情级数据。** 每条会话分别查询最新消息、按需读取主域、扫描审计会话和附件、汇总用量，继而重读最新 `session.json` 取 reason。列表可以按页批取消息及主域，一次提取更新时间、provider、模型和摘要；仅详情读取附件及用量。另一个独立开销是已结束会话的详情仍每 2.5 秒刷新，可随任务活动状态启停，保留跨窗口续聊后的刷新入口。[列表](../src/aichiver/packages/console/conversations.py#L65) · [审计文件遍历](../src/aichiver/authoring/conversations.py#L190) · [详情轮询](../frontend/src/features/conversations/Page.tsx#L248)

14. **主域列表重复读同一组主域、包和黑名单。** 首次分页查询拿到 writer 和黑名单，随后又按这组域名查询路由。一次列表读取可直接使用已有的路由状态表达式，同时投影 writer、黑名单及等待状态，也避免两次查询读取不同提交时点。保留独立的策略读取。[主域列表](../src/aichiver/application/domains/service.py#L34) · [路由表达式](../src/aichiver/packages/routing.py#L52)

15. **默认 Capture 列表每个分支都 JOIN URL 表。** 在没有文本或主域过滤时，游标、ID、时间和 HTTP 状态取自 Capture 自身，选中页另有批量 graph 验证。查询可只在谓词真正用到 URL 或域名时才 JOIN。验收需对比 GET/POST 混排、同 ID 跨 namespace、分页边界和损坏 graph 的错误处理。数据库耗时需要用普通规模的 EXPLAIN 验证。[候选查询](../src/aichiver/archive/queries.py#L132) · [分页验证](../src/aichiver/api/archive/history.py#L133)

16. **预览进程每次恢复都重新清理已丢弃的历史。** `_recover` 扫描所有历史 config，已完成清理的记录仍经 settle 和 discard；discard 内先 pause 写状态，再删除快照并再次写 discarded。把成功清理的终态作为下次启动的跳过条件。中间失败仍要能重试，快照与 cgroup 的路径归属检查保留。[清理](../src/aichiver/authoring/review_preview.py#L298) · [启动恢复](../src/aichiver/authoring/review_preview.py#L333)

17. **每次最终验证都在分支里清空全部 LLM 任务历史和完成游标。** 私有分支不开调度器，待解决的实际问题是进行中的 writer 会影响路由。缩到处理会妨碍试运行的活跃 writer，可以减少 PostgreSQL 和 Btrfs 写入量。变更前核对试运行可见的任务、外键、目标包及跨包路由；尚未测量空间收益。[分支初始化](../src/aichiver/authoring/testing.py#L362) · [writer 判断](../src/aichiver/packages/routing.py#L18)

18. **Template Tree 验证同一页面时重建相同索引。** 原始 plan 和经 codec 往返的 plan 都必须实际抽取校验，但两次 `assert_extract` 各自 canonicalize 同一页。单页探针计数为两次。可在同一页内共用深度和偏移索引，保留两种 plan 的独立结果比对，逐页释放即可。[两种 plan 的验证](../src/site_package_sdk/template_tree/induce/certification.py#L45) · [页面索引](../src/site_package_sdk/template_tree/extract.py#L154)

## 可删除的实现和维护负担

19. **孤立模块和测试专用接口。** `feedback_limits.py` 定义的两个常量在当前代码和测试中均无调用，生产可达性测试明确报出这一模块。可直接删文件。`LlmQueue.identities()` 只有测试调用，可用已有成员查询和长度断言。`extract_page_features` 的任意三组词适配只有测试调用，抓取与审核都走已规范词表入口；测试需要的组装可留在 fixture。[孤立常量](../src/aichiver/feedback_limits.py#L3) · [队列方法](../src/aichiver/authoring/queue.py#L57) · [词表适配](../src/aichiver/learning/topic/features.py#L81)

20. **验证器可选参数和旧候选自动重验。** 生产唯一的 WorkflowService 构造总会注入快照验证器，测试省略参数才会走另一套回滚验证。将依赖设为必填，测试显式注入适配器。另有专为旧候选实现的 `legacy_review`，缺少匹配快照时普通打开也会重跑 prepare/trial。按 fresh-only 要求可移除隐式重跑；缺凭据时界面应提供明确重建操作，保留当前候选重验和已完成验证的崩溃恢复。[可选分支](../src/aichiver/authoring/jobs.py#L498) · [生产注入](../src/aichiver/app.py#L269) · [旧候选分支](../src/aichiver/authoring/review_preview.py#L180) · [旧约定](writable-snapshots.md#L34)

21. **前端有两组退役请求，以及一个恒冗余的缓存标记。** 域名页和归档页都已使用带筛选的 `CaptureRecords`，旧 `domainCaptures`、`archiveApi.history`、专属 query key 和只配套这些请求的类型/测试可以删除。旧 HTTP 服务是否下线另见下节。SPA 回退只有在解析出实际 `index.html` 时才为真，其唯一运行时判断同时检查实际路径的 `.html` 后缀，故 `spa_fallback` 布尔值及其传递也可删除。继续服务 index 回退和 HTML 缓存策略。[归档请求](../frontend/src/features/archive/api.ts#L10) · [域名请求](../frontend/src/features/crawl/api.ts#L72) · [回退解析](../src/aichiver/packages/frontend/materialize.py#L93) · [缓存判断](../src/aichiver/api/frontend.py#L342)

22. **为 Claude 消息展示去重而计算 SHA-256。** 服务端为每个带 ID 的完整文本块计算截断摘要，仅用于时间线区分重复块。项目需求明确排除了对模型输出和重复展示作摘要。以 provider 消息 ID、角色和块位置定位，直接比较完整块内容即可。保留同一消息 ID 下内容不同的完整块，以及 Codex 按 item ID 更新的行为。[消息投影](../src/aichiver/authoring/conversations.py#L55) · [合并显示](../frontend/src/features/conversations/SessionTimeline.tsx#L34) · [需求约束](requirements-and-framework.md#L18)

23. **一轮专用的证据脚本和正式回归测试混在同一实验入口。** `review_sol_r01.py`、`record_terra_r01.py`、`review_notes_r01.py` 等绑定具体轮次、候选和审核原文。将这类脚本随对应轮次证据归档，保留可复查性，今后复用正常的 run、evaluate 和 review 入口。相反，HTTP listener、SDK 帮助、生产快照行为测试虽然放在实验树，却覆盖当前产品，默认 `pytest` 只收集 `tests/`。这类测试可按依赖迁入 unit/integration，保留真实快照测试的 opt-in 条件。[一次性脚本](../local_experiments/site_ai/pixiv/historical_scripts/dual61-max-20261106-r01b/review_sol_r01.py#L14) · [轮末笔记记录](../local_experiments/site_ai/pixiv/historical_scripts/dual61-max-20261106-r01b/review_notes_r01.py) · [产品行为测试](../tests/integration/authoring/preview/test_review_preview.py) · [收集范围](../pyproject.toml#L65)

24. **文档合同测试用当前文件系统验证所有历史审计。** 全仓相对链接检查实际失败，39 处缺失全部位于 7 份过去的审计或实施结果中。例如 10 月报告指向的 learning stream 已从工作树删除。这条规则会让正常删代码引发与当期产品无关的测试失败。现行文档继续对当前路径做强检查，历史报告按各自基线保留；有可用的基线版本时可跳转该版本，无须为让测试通过重写历史结论或恢复已删模块。[测试的扫描范围](../tests/contract/test_repository_structure_doc.py#L36) · [实例](2026-10-28-redundancy-and-workflow-audit.md#L153)

## 需决定的产品范围

- **Frontier 与 Learning 的现行合同。** 需求仍描述单队列、fast feedback、link direct/one-hop 和按 mode 分阶段启用。当前实现与策略文件使用新 URL 和复抓两条调度通道、页面模型和 recrawl 配额，当前 policy 类型没有该 mode。把任一整套机制定为冗余前，需确认当前产品采用哪套调度和评估语义，再统一现行文档、配置和行为验收。旧报告仍保留其原结论。[现行需求入口](requirements-and-framework.md#L162) · [实际调度](../src/aichiver/crawl/frontier/state.py#L168) · [策略类型](../src/aichiver/learning/policy.py#L109) · [配置](../config/topic-learning-policy.json#L17)
- **旧 HTTP 接口是否继续作为产品接口。** 仓内已迁移的页面都能使用统一 Capture 列表。`/api/domains/{id}/captures` 还定义了缺域 404 和同秒排序，`/api/archive/history` 还提供顶层 URL 与自身游标。前端封装可以先删；产品仍需要这些对外行为时，共用底层查询和投影即可。下线则同步更新 API 清单和相应测试。[域名查询](../src/aichiver/application/domains/service.py#L97) · [URL 历史](../src/aichiver/api/archive/history.py#L35) · [API 清单](api-route-inventory.md)

## 结构与删改边界

平台的三个实际入口是网页保存与离线 replay、主题 Frontier 和 Site-AI。在线 CLI 与前端通过 HTTP 使用同一宿主；宿主协调抓取、学习和任务结算，package 在常驻 Cell 中通过 SDK 访问资源。PostgreSQL 记录 URL/Capture 身份、调度与发布状态，packfile 存正文，Git commit 决定 package 源码。实验控制器驱动这些入口并在运行状态外留证。这些边界决定了哪些重复工作可以合并。[平台架构](architecture.md) · [Runtime 合同](site-ai-package-runtime-contract.md) · [实验约束](../AGENTS.md)

归档的条件写入比较最新完整 Capture graph，离线读取验证选中的 graph 和正文，URL digest 命中复核原始 path。发布时的 commit、审核 epoch 和事务内 currentness 保护跨时间点的变化。可编辑候选预验证、提交后的确切版本验证、正式库 activation prepare 各有自己的输入与副作用。这些约束在上文精简后仍有消费者。[持久化合同](persistence-principles.md#L225) · [发布流程](rollout.md) · [审核快照](writable-snapshots.md)

实验继续保留每轮重置、完整 LLM 配置 API 导出恢复读回、冻结设计原则逐项验收、轮末整份 GLOBAL_NOTES 审核、原文及删除理由归档。平台表保护沿用 metadata 与迁移表名注入 authoring prompt。以上发现无需引入数据库权限拦截或运行时 schema 巡检。[项目约束](../AGENTS.md)

## 验证记录

- 7 个选定的 Python 测试文件合计 **52 通过、1 失败**。失败是 `test_every_application_module_is_reachable_from_production` 报出 `aichiver.feedback_limits`，对应第 19 项。另行运行分页、域名 Capture 和会话测试，20 项通过。
- 全仓 Markdown 相对链接测试单独运行失败，39 处均属于第 24 项。已另行核对本报告的本地链接及行号。
- 临时 Git 仓与纯函数探针覆盖第 1、2、3、5、7、10 项。计数 provider 和单页 Template Tree 探针分别覆盖第 9、18 项。52 个通过用例也包含沿用旧实验预期的断言，不能据此推出实验判定正确。
- 本次未调用真实模型或目标站点，未启动真实 PostgreSQL/Btrfs 试运行，未运行全套测试或负载压测。数据库查询、解析和写入次数的推断来自当前调用链；性能收益没有折算成吞吐或耗时。

## 实施结果

以上 24 项已按用户决定落实。前文是实施前的审查记录。最终验证在 Btrfs 快照中直接解析宿主提交的原 OID，审核复用已验证的快照。现行 Frontier 与 Learning 合同按首抓、复抓双通道和页面模型更新。归档和域名页面统一访问 `GET /api/archive/captures`，旧 history 与域名 captures 路由已下线。[审核快照](writable-snapshots.md) · [调度合同](g2-topic-frontier-loop.md) · [接口清单](api-route-inventory.md)

普通轮次在专用子卷、PostgreSQL 集群和 cgroup 中执行。完整 LLM 策略经 API 恢复一次并读回。提交前和轮末核对实际冻结输入，静态源码得分已从接纳及排名中删除。真实读回和冻结原则的逐项审核分别归档。9 份单轮工具保存在本机历史目录，11 份覆盖产品行为的测试已归入常规测试树。[实验入口](../local_experiments/site_ai/README.md)

实施验证包括默认 Python 3586 项和前端 238 项通过，前端生产构建通过。定向隔离 PostgreSQL、Btrfs、Chromium 测试覆盖工作流 0、父提交、预览恢复、人工标签优先及最长搜索词翻页。新实验集群实际验证了迁移、bootstrap、重启、从运行或停止的上一轮导出配置，以及分支写入隔离。默认 Python 用例不包含默认筛除的 685 项集成测试。没有发起付费模型调用、目标站点抓取或负载压测。
