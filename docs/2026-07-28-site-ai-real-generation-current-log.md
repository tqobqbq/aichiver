# Site-AI 真实生成历史实验日志

> 历史实验记录：本文逐轮保留当时的编号 crawler/codec、draft tool和validation行为，只用于解释旧
> benchmark结果，不是当前package契约或实现计划。fresh入口、Git、validation、审核和默认零持久化以
> `docs/requirements-and-framework.md` 与 `docs/site-ai-package-storage-simplification-plan.md` 为准。
> 不得从本文恢复N.py/codec配对、固定尝试次数、manifest、trial schema或旧package状态。

本文长期保留并持续记录 2026-07-28 起、基于当前实现的真实 LLM 调试轮次。更早的冻结评测
过程只在 Git 历史中保留，不再维护单独正文。

共同边界：每轮使用 fresh 隔离 SQLite、artifact、draft、generated scripts 和 Codex home；只把 approved
跨站点知识输入模型，candidate 与本日志均不输入后续生成；代理只经匿名池暴露；单轮固定 model/effort，
不使用第二个 LLM judge，不 promotion。

## r14 基线

- 配置：`site-ai-agent-autonomous-v57`、`site-ai-generation-guide-v50`、`gpt-5.6-luna/high`、1200 秒。
- 结果：三个入口抓取成功；98 次工具调用；4,977,148 reported tokens；会话 deadline 结束。
- 产物：5 个 codec、`0.py` 至 `2.py`、`router.py`；未完成全部脚本、plans、finish、staging 或 live execution。
- 确定性发现：早期纵向切片有效；首次 `validate_draft` 因 `live_checks=[]` 被 schema 拒绝；
  `read_reference_file` 不接受目录已列出的 `symbol`；codec edit target 未直接说明动作兼容类别。
- 泄漏：prompt/rollout/draft 对代理地址、源码仓库、冻结日志和旧轮内容均无真实命中。

## r15

- 假设：完整 live-check 前置条件、符号级 public reference 和 codec 动作提示可消除 r14 的契约浪费，同时
  保留早期纵向切片。
- 配置：`site-ai-agent-autonomous-v58`、`site-ai-generation-guide-v51`、reference v10、
  `gpt-5.6-luna/high`；1800 秒；160 tools、9,000,000 cumulative、650,000 uncached 上限；20 次探索抓取。
- Preflight：ready；23/23 MCP 精确；代理可达；fresh UUID workspace；仓库、源 Codex config/auth/session、
  旧 runtime 与外层进程不可读；approved 输入 736 bytes，文件 SHA256
  `1b01d7793d08945704adc81a056c593a1c763169ce03911b38ec05db82b12f00`。
- 结果：deadline 失败，未 staging/live execution。78 次工具调用，其中 63 次 MCP；3,320,521 reported
  tokens，3,029,248 cached input，270,491 uncached input，20,782 output，8,753 reasoning；所有 watchdog
  仍在预算内。
- 正向证据：生成 3 组 codec/crawler 与 router；首次 `validate_draft` 提交完整 7-key artifacts、3 个非空且
  逐 crawler 覆盖的 live checks，进入真正修复队列；三次完整校验将 issue count 从 12 降至 3；新增
  `symbol` 调用全部成功。
- 最终阻塞：三个 crawler 均残留 `generated-code capability policy: attribute group is not allowed`。该错误
  没说明 regex capture 的允许写法；模型连续改动其他代码但未替换 `.group(...)`，并在 deadline 前最后一次
  未验证 patch 中引入签名/名称回归。说明当前失败首先是工具错误可操作性和时间边界问题，尚不能归因于
  codec 或 live 数据质量。
- 泄漏：内建审计 786,489 chars 通过；另扫 prompt 12,269 chars、rollout 862,352 chars、draft 699,488
  chars，代理地址/端口、源码仓库、冻结日志、评测 ID均为 0。`r13/r14` 各一处仅位于随机编码串。
  approved 前后集合哈希均为 `68ab29e345e36164ca8624f66470e2932d77cae443bd669453f7709a99ea7822`；
  无 candidate 产出。

## r16

- 配置：`site-ai-agent-autonomous-v58`、`site-ai-generation-guide-v52`、`gpt-5.6-terra/high`、2400 秒；
  160 tools、9,000,000 cumulative、650,000 uncached+output 上限。
- 结果：2400 秒 deadline；88 次工具调用；4,539,096 total，其中 4,363,776 cached、155,353 uncached input、
  19,967 output。没有 finish、staging 或 live execution。
- 正向证据：探索并生成三种 listing、小说 detail、artwork detail 共 5 组 crawler/codec 与 router；抓取 7 个 HTML
  和 2 个 JSON 成功样本，说明 `terra/high` 能识别 listing→detail 与 API enrichment，不是能力不足。
- 主要浪费：常驻 prompt 约 12.3K chars，模型又调用了不应使用的内建命令/文件路径；大量 raw artifact 与契约
  猜测使 5 个 codec 合计约 832KB。工具错误仍缺少可复制的允许形状，最终未形成完整 artifacts。
- 安全：当时 rollout 审计报 5 个 host/prior-workspace 类命中并 fail closed；该轮不能作为无泄漏样本。

## r17

- 只完成 `v59/g53` fresh preflight：3.76 秒、status=`ready`，没有正式 run 报告、rollout 或模型调用。
- 因没有模型证据，本编号不计入 prompt/模型质量，也不作为成本样本；实现随后升级到 v60 再运行。

## r18

- 配置：`site-ai-agent-autonomous-v60`、`site-ai-generation-guide-v53`、`gpt-5.6-terra/high`、1800 秒；
  与 r16 相同的三项 stream budget。
- 结果：约 1791 秒时累计 9,155,849 tokens 超过 9,000,000 上限；114 次工具调用；无 finish、staging 或
  live execution。uncached input 169,939、output 30,774。
- 正向证据：常驻模型输入降至约 6.9K chars；生成 4 组 crawler/codec 与 router，并真实探索 novels 第二页、
  novel detail 和 novel API。
- 主要失败：反复 draft/codec 修复和一次 live-check 失败耗尽累计预算；4 个 codec 仍约 891KB，详情、媒体和完整
  数据流没有通过真实执行证明。该轮首先暴露宿主 validator/loader 与 live gate 不一致，不能归因于 effort。
- 安全：代理仍只经匿名池使用；无 candidate knowledge 被带入下一轮。

## r19

- 配置：同一 `terra/high`，v60/g53，2400 秒；用于隔离验证 r18 后的宿主修复。
- 结果：1517 秒、120 次工具调用、5,461,095 total；632,812 uncached input + 29,307 output = 662,119，
  超过 650,000 上限，尚余约 882 秒。没有 finish、staging 或正式 package/record。
- 正向证据：模型用真实数据确认 novels 为 30 items/page、manga/illustrations 为 60 items/page，抓到小说全文
  与 artwork detail API；三个 listing codec 各用第一页和第二页验证，codec 总体缩到约 169KB。当前宿主修复后，
  用该轮 novels 草稿在 disposable DB 真实重放已能产生 1 条 record，证明原始 live-loop 是宿主缺陷。
- 语义失败：最终主动收缩为三个 listing crawler，只把每页 title/description 拼成一个字符串；丢失作品 ID、
  detail URL、作者、tags、页面/媒体计数、创建更新时间、total/lastPage 和 item 边界；router 无 detail 路由，
  无 listing→detail、分页终止或媒体 bytes。因此即使预算终止被标为 inconclusive，产物质量也明确不合格。
- 成本根因：12 次参数有效的 live check 在网络前重复返回不可诊断 `ValidationError`；首次失败后的盲修消耗约
  405 秒、38 tools、2.52M total 和 342,478 uncached+output。先修工具反馈与强制 flow gate，继续使用
  `terra/high`，不通过提高 effort 掩盖确定性错误。
- 安全：prompt、普通工具输出和草稿未出现代理 endpoint、源码仓库或旧轮产物；但现有自动审计跳过 Codex
  bootstrap 的 system/developer/user response items，因而报告的 0 violations 不完整。r20 前必须覆盖真实
  bootstrap 输入，并区分 CLI 自带环境信息与项目/评测身份泄漏。

## r20 前基线

- 当前 approved 输入只有
  `site-types/search-listing/embedded-state-pagination.md`，751 bytes，SHA-256
  `5169f4489333355e30b56afe7aaa6778900b5a926d1548a0f5cc5313a6230978`；内容通用、无站点事实。
- 先完成 batch live-check、listing→detail/pagination flow、全媒体 artifact、source provenance 与完整模型可见性
  gate，再 fresh 运行。只有首次完整 staging + live execution 合格后，才开始 Luna/Terra/Sol 与 effort 矩阵。

## r20 宿主诊断

- 首次真实 CLI bootstrap 探针发现模型能看到源 Codex/RTK 与 native helper 的宿主路径；随后把 Codex 与 zsh
  映射进每轮随机匿名 runtime，禁用源 RTK，并使同一匿名 session 的 continuation 可幂等复用。第二次探针实际
  调用 `list_fetch_routes`，完整 rollout 的内建与独立泄露审计均为 0。
- `r20` 在模型启动前因 Unicode 入口与持久化 wire URL 比较不一致而失败；改为统一 canonical wire identity。
  `r20b` 也在模型启动前失败：disposable SQLite 评测错误依赖生产 PostgreSQL 全局限流。增加仅评测可用的
  进程内 limiter 后，fresh 三入口被动探针 3/3 成功。两轮都不计模型质量或成本样本。
- 同期补齐静态 flow schema：live check page type 必须等于 codec page type；listing discovery、inline entity、
  pagination 字段必须进入 required fields；Next URL 的目标 crawler/codec 必须具有兼容 page type、record type
  和字段 contract。raw-text script codec 另以真实草稿完成 parse/fixed-point/compile 回归。

## r20c

- 配置：`site-ai-agent-autonomous-v62`、`site-ai-generation-guide-v55`、`gpt-5.6-terra/high`、2400 秒；
  160 tools、9,000,000 cumulative、650,000 uncached+output 上限；fresh DB、artifact、draft 与 Codex home。
- 结果：共享 deadline 失败，未 finish、staging 或 live execution。79 次工具调用；3,843,143 session total，
  3,621,632 cached input、201,717 uncached input、19,794 output、8,149 reasoning。模型抓取 12 个探索 URL，
  其中 8 个成功、4 个错误 Ajax 猜测返回 404；连同 3 个被动入口共存有 15 个 capture。
- 正向证据：模型识别了第二页、artwork detail、artwork pages API 与 novel detail API，生成一个约 162KB 的
  listing codec、crawler、router 和主动 plan；首次完整 draft validation 最终只剩两个 `.group(...)` 能力策略
  错误，并在超时前修正了其中一个文件。这说明 `terra/high` 能理解内容/API/媒体链，失败不是 effort 不足。
- 过程根因：约 15 次调用浪费在可由 schema 直接说明的接口猜测，包括 artifact ID、reference 分页、codec
  contract 层级、draft 文件读取和完整 artifacts 包装；另有 4 次未经证据的 Ajax 路由猜测。实现直到第 61 次
  工具调用才开始，第一次参数有效的完整 validation 已接近第 79 次。当前工具描述因此改为直接暴露高频参数
  形状，guide 要求先形成最小完整 artifacts 并用首个 bounded report 驱动工作队列。
- 语义结果明确不合格：router 只覆盖 novels 入口；manga 与 illustrations 未进入 passive crawler；没有可达的
  detail crawler/live check。主动 plan 虽尝试三类 listing、detail 和完整 artwork media，却不能替代缺失的入口
  routing 与静态 provenance，且尚未执行。strict validation 现直接审计所有代码持有入口的结构化 routing，使
  这种部分包不能进入 staging。
- 安全：宿主审计覆盖 577,656 个模型可见字符并报告 0 violation；独立重扫 canonical response items、草稿、
  源 RTK shingles、代理禁值和 93 个旧轮标识仍为 0。模型只看到随机匿名隔离命名空间。approved 知识前后
  未变，本轮没有 candidate。

## r21

- 配置：`site-ai-agent-autonomous-v65`、`site-ai-generation-guide-v57`、`gpt-5.6-terra/high`、2400 秒；
  160 tools、9,000,000 cumulative、650,000 uncached+output 上限。fresh preflight 为 ready，26 个精确匿名 MCP
  tools 全部通过；prompt 5633 bytes，approved 输入仍只有 751-byte 通用 topic。
- 结果：共享 deadline 失败，未 finish、staging 或 live execution。85 次 MCP 调用；5,724,638 session total，
  5,363,200 cached input、328,557 uncached input、32,881 output、12,170 reasoning；stream observer 的
  cumulative 口径为 5,598,625，两个 token gate 均未耗尽。
- 正向证据：三个入口和三类第二页均成功；另抓取 novel 全文 API、artwork detail/pages API，共有 11 个成功
  capture。模型在前半程即生成 codec/crawler/router/plan；计划投影小说全文和图像页列表，尝试为全部图像调用
  `store_artifact`，说明内容/API/媒体方向并非 model/effort 能力不足。
- 最终根因：证据已把三个 listing 分成独立 structure group，但模型只用 novels captures `[1,4]` 诱导一个
  codec，并让 manga 与 illustrations 也路由到它。novels 两页通过，manga `[2,5]` 和 illustrations `[3,9]`
  均为 `root_anchor_absent`。bounded validator 把关键证据压成 `historical_drift/tag_listing`，模型随后连续修改
  page type 和 URL patterns，而没有拆成三个编号 crawler/codec，直到 deadline。
- 计划审计也明确不合格：cursor 只在完整五实体批次后更新，受 `BudgetExhausted` 中断会重复抓取同一批；
  媒体循环没有 media offset；完成首轮后永久 return，周期运行无法发现新增内容；记录缺少 crawl time，媒体
  fetch 不校验状态和内容类型，且本轮没有真实下载图片二进制。标准 `0.py` 也没有把 plan custom-table 输出接入
  crawler live records。
- 安全：内建合并审计覆盖 813,890 chars，prompt 7119 chars、canonical rollout 806,771 chars 均为 0 violation；
  独立剔除 recorder-only metadata 后复扫代理禁值、真实宿主/repo/runtime、源 Codex 路径、评测标识和 253 个旧轮
  标识仍为 0。approved 未变，无 candidate。
- r22 前修复：validator 现在返回 capture IDs、structure group、推荐诱导样本和明确的 split action，并区分
  `sample_indices`；渐进 guide 要求每个 routed structure group 由配对 codec 验证，补齐高频 plan API、逐实体/媒体
  checkpoint、周期 watermark、crawl time 和响应资格规则；新增显式、bounded、rollback-only
  `execute_plan_check`，仍不在 finish 中隐式执行网络。

## r22 fresh preflight

- 配置：`site-ai-agent-autonomous-v68`（6459 bytes）、`site-ai-generation-guide-v59`、production-source
  snapshot v13、`gpt-5.6-terra/high`；默认 stream gate 为 160 tools、12,000,000 cumulative、
  1,000,000 uncached input+output，单会话 2400 秒。
- 代码硬门：全量 `test_site_ai_*` 与 CLI runtime 单测通过（约 1,440 项）；Codex 0.146 read-only integration
  canary、`py_compile` 和 `git diff --check` 通过。
- clean-room：fresh 实快照含 379 个模型可见文件、4,143,184 bytes，aggregate SHA-256
  `547bcac97af0ec8624c271bfc4cf6b3d11624a0fde5a5655b6297f5bcc363120`；测试、benchmark、日志、生成产物、
  instruction 文件和本地配置均不在清单。目标站点、主题词、代理、宿主绝对路径及历史小写 `rNN` 零命中；
  正式 MCP executor 的 list/search/read 与任意顶层 Python symbol 投影通过。
- 无模型 preflight：fresh UUID 报告 status=`ready`、`uses_real_llm=false`，耗时 7.24 秒；28/28 MCP tool
  surface 精确，stdio initialize/tools-list、代理 TCP、三入口同 apex、751-byte approved-only 知识、动态隔离
  Codex home、source config/auth/repo/旧 runtime 拒绝、workspace 只读 canary 全部通过。preflight workspace 未保留。
- 本轮 prompt 修正了站点来源数据与 host guide/schema/validation/approved knowledge 的权威层次，并把 apex
  限定为 package ownership/entry-routing scope；完整相关生产源码仍可按需读取，不要求预读。

## r22

- 配置：`site-ai-agent-autonomous-v68`、`site-ai-generation-guide-v59`、source snapshot v13、
  `gpt-5.6-terra/high`、2400 秒；160 tools、12,000,000 cumulative、1,000,000 uncached+output 上限。
- 结果：2374 秒、147 次 MCP 调用、12,039,954 cumulative tokens，因超过累计上限而结束；其中
  11,705,088 cached input、289,101 uncached input、45,765 output。没有 final envelope、staging、正式
  package/record/plan 或 live execution。第五次 `validate_draft` 曾让六组 crawler/codec 静态通过，但后续
  三次修改 `plans.py` 使该结果失效；四次 `execute_plan_check` 均失败。
- 正向证据：模型识别三类 listing、小说 detail、两种 artwork HTML 结构、小说全文 API 与多页图片 API；草稿
  代码尝试保存小说正文、全部 artwork 图片 bytes 与 artifact refs，说明 `terra/high` 的站点理解不是主要瓶颈。
- 宿主根因：评测父进程启用了 SQLite custom-table 支持，但隔离 MCP 子进程未继承该开关，导致所有计划写入
  被误报为 `postgresql_required`。补齐环境白名单后，用最终草稿重放首周期观测到 32 次写入；第二周期真实
  失败为 allowlisted `mapping_key_missing`，原因是一类 listing item 没有模型假定的 `id`。计划门现返回受限的
  `failure_phase` 与 `execution_error_kind`，不暴露异常正文、URL 或站点数据。
- 语义结果仍不合格：listing 只把 discovery/next URL 写进 record，没有提交到被动流；早期计划每页只处理
  第一项后推进页码，最终计划又退化为仅保存 listing metadata；没有可靠 watermark、item/media offset 或
  failure/backoff。artwork router 还按样本 ID 阈值猜测结构，终止公式脆弱，真实图片 bytes 未执行验证，六个
  codec 合计约 833KB。
- 成本根因：一次 `validate_draft` 返回约 69.5KB，其中 repair targets 约 50.9KB，并持续留在长上下文中。
  默认反馈现降为按 codec/file 和 kind 轮转的 24 项，保留总数与省略计数；live check 对 listing flow、runtime
  primary content 和 `expect_media=true` 改为条件式强制。继续使用 `terra/high`，不以提高 effort 掩盖流程缺陷。
- 安全：内建审计覆盖约 155.7 万模型可见字符并通过；独立审计到第 129 次调用仍对真实代理、宿主仓库、评估
  日志、历史 UUID/轮次、approved/candidate 读取保持零命中。18 次 live fetch 全部只使用 `pool:auto`；approved
  仅更新为 1276-byte 通用分页/checkpoint/detail-routing 原则，SHA-256
  `6561e4ead84a10353b0ffdbcd3e91638ae3fa724a19397a713b06185306a9a8c`。

## r23 fresh preflight

- 配置：`site-ai-agent-autonomous-v69`（6483 bytes）、`site-ai-generation-guide-v61`、production-source
  snapshot v15、`gpt-5.6-terra/high`；2400 秒；160 tools、12,000,000 cumulative、1,000,000
  uncached+output 上限。
- 代码硬门：完整 `test_site_ai_*` 与 CLI runtime 单测、聚焦 prompt/MCP/reference/flow/tool-catalog 回归、
  `py_compile` 和 `git diff --check` 全部通过。validator repair targets 默认 24 项并跨 owner/kind 确定性分层；
  prompt、guide、MCP direct description、tool schema/result 与 validation retry 对 mandatory live 条件一致。
- clean-room：fresh v15 快照含 379 个模型可见文件、4,149,501 bytes，aggregate SHA-256
  `31c3335f3b34d40e1eeb030cbe84be7135342aecbf89892b6a6bb72923047ab8`。独立正向规则重算、manifest、逐文件
  hash、只读 `0444`、list/search/read 与四种 symbol 投影均通过；目标站点/入口/主题、代理/IP/端口、宿主路径、
  r22 UUID/标签与测试、benchmark、日志、artifacts、本地配置、instruction 文件均零泄漏。
- 无模型 preflight UUID `2d9db491-8b58-4f29-a1ec-e205ef31e1bc`：6.7 秒、status=`ready`、
  `uses_real_llm=false`；31/31 总检查与 28/28 MCP surface 通过。代理 TCP、三入口同 apex、1276-byte
  approved-only 知识、SQLite plan storage 跨 MCP 透传、动态隔离 Codex home、源 config/auth/repo/旧 runtime
  拒绝和只读 workspace canary 全部通过。

## r23

- 配置：与 fresh preflight 相同的 `v69/g61/source-v15`、`gpt-5.6-terra/high` 和三项预算；真实运行 UUID
  `569ed35f-4065-488e-b12c-c3b7bdea79cc`。
- 结果：模型在 620.45 秒主动拒绝，远早于 2400 秒 deadline；101 次 MCP 调用；4,762,456 total tokens，
  其中 4,572,416 cached input、178,271 uncached input、11,769 output、5,615 reasoning，
  uncached input+output 为 190,040。没有预算耗尽、validation、staging、正式 package/record/plan 或 live execution；
  partial draft 按契约删除。
- 正向证据：模型分别识别并诱导三个 listing、novel detail 和两种 artwork HTML 结构，共六个 codec；各自的
  代表 capture 通过 round-trip/shared-markup 检查。它正确拒绝按样本 ID 阈值拆路由，并确认同一 detail URL
  形态存在两个无 URL 可见判别条件的已观测结构组。相比 r22，本轮更快且显著降低 uncached 与输出成本。
- 确定性根因：代码已有低频 `merge_page_codecs`，但模型可用接口只接受 inline codec 全文并返回合并全文；
  普通 draft writer 又被正确禁止修改 codec。因此模型无法把两个已验证结构安全地合并并持久化为同一 crawler
  可用的 root-oneof codec，拒绝是对真实宿主工具缺口的准确判断，不是 `terra/high` 质量不足。
- 下一步：提供 draft-relative、摘要 CAS、原子写入且仅返回 bounded summary 的结构化 merge 工具；要求合并后
  对每个来源结构组重新验证。把这一通用恢复路径加入 direct map/渐进 codec guide，并补全常规 runtime enrichment
  的高频公开签名，减少本轮 11 次 reference read 与 7 次 reference search 所反映的接口查找成本；保持完整
  clean-room 生产源码可按需读取。
- 安全：内建模型可见性审计覆盖 707,096 chars 并通过；17 次 live fetch 全部只使用 `pool:auto`。真实代理、
  宿主仓库/runtime、旧轮 UUID/日志/candidate 均无真实模型可见命中；随机编码文本中的单个 `r22` 子串不构成
  历史内容泄漏。approved 输入未改变，本轮没有 candidate。

## r24 fresh preflight

- 针对 r23 的确定性工具缺口，新增 draft-relative `merge_page_codecs` direct tool：输入 2-8 个编号 codec 路径和
  form 名，输出按 `absent`/精确 SHA-256 CAS 原子创建或替换；输入经 no-follow 读取并在提交前复核，结果规范化、
  重解析、编译且只返回 bounded path/hash/count summary。合并后必须在每个 form 的 captures 上重新验证。
- 提示配置：`site-ai-agent-autonomous-v70`（6479 bytes）、`site-ai-generation-guide-v62`、production-source
  snapshot v16。渐进 package guide 补齐 `site_ai_record_view`、`fetch_http` 与 `store_artifact` 高频签名；evidence
  guide 明确普通 HTTP error 不是代理传输失败；完整 clean-room 生产源码仍可按需 search/read/symbol 投影。
- 代码硬门：完整 `test_site_ai_*`、CLI runtime、template-tree oneof/tool 回归以及聚焦 path/CAS/MCP/prompt/reference
  测试全部通过；`py_compile` 与 `git diff --check` 通过。新增测试覆盖两个 form 的真实提取、source/output 竞争、
  同路径替换、非编号路径、重复输入、page-type 冲突、symlink 拒绝和不返回 codec 全文。
- clean-room：独立 v16 快照含 379 个模型可见文件、4,164,847 bytes，aggregate SHA-256
  `af5a665edbb33a1b95b0bfa41df7dc7f47c3d78e943dc7cdb5210b6691212266`，manifest SHA-256
  `c80b633d21b9d7dd06b4f8516d20638a028288caeb4a1cf6b185868206d8665f`。所有文件 `0444`，无 symlink、特殊或
  executable 文件；目标站点/入口/主题、代理/IP/端口、真实仓库/runtime 和 r23 UUID 均零命中。实际 MCP
  list/search/read 与 `_merge_page_codecs` symbol 投影通过且不返回 host path。
- 无模型 preflight UUID `20260731T053710Z-3806c05e`：5.85 秒、status=`ready`、`uses_real_llm=false`；31/31
  总检查和 29/29 精确 MCP surface 通过。代理 TCP、三入口同 apex、1276-byte approved-only 知识、SQLite plan
  storage、动态隔离 Codex home、源 config/auth/repo/旧 runtime 拒绝和只读 workspace canary 全部通过。

## r24

- 配置：`site-ai-agent-autonomous-v70`、`site-ai-generation-guide-v62`、source snapshot v16、
  `gpt-5.6-terra/high`、2400 秒；真实报告 `20260731T053832Z-1aa71a2e`。
- 结果：1515.24 秒时耗尽 160 次 completed-tool-call 上限，尚余约 883 秒；10,235,664 session total，
  9,951,488 cached input、253,098 uncached input、31,078 output、11,942 reasoning。没有 final envelope、
  staging、live/plan check 或正式 package/record；评测分类为 inconclusive，但最终草稿语义明确不合格。
- 正向证据：模型识别三个 listing、novel detail、两种 artwork HTML、小说全文 API 和多页图片 API；新的
  draft-relative merge 工具成功把两种 artwork codec 原子合并为 root oneof，并在四个来源 HTML capture 上
  fixed-point/compile/round-trip 全部通过。五组 crawler/codec 与 router 均已生成，图片循环调用
  `store_artifact` 并保留 artifact refs，说明站点理解和 `terra/high` 本身不是首要瓶颈。
- 确定性宿主根因：codec 抽取的 nested root-oneof record 会被公共合同压平成 top-level `form`，但 historical
  gate 和 `ScriptBase` 又把该 flat record 直接交给只接受 nested oneof 的 renderer，导致三个 artwork 样本稳定
  渲染为空。单独 `validate_codec` 无法暴露该缺口。模型随后加入固定 HTML fallback 试图绕过，但 historical
  gate 不执行 crawler render override；这种占位回放无论自动门禁结果如何都不可接受。
- 其他失败：首次完整 validation 才反馈生成代码禁用 `urlparse`、`.query` 和 `Match.group()`，造成一次可避免
  的全包修复；多个超限/空形状 draft 调用和 13 次 source read、12 次 source search 加剧浪费。三个 listing
  只保存 discovery/next URL、未提交到被动抓取流；媒体/API 条目失败被静默跳过；router 的 novel query 判定过宽；
  模型以“没有 cursor API”为由声明 `active_crawl=false`，没有利用稳定作品 ID 和 durable dedupe 构建周期 frontier。
- 安全：内建审计覆盖 1,459,602 个模型可见字符，prompt、rollout 与草稿对真实代理、仓库/runtime 和旧轮产物
  均为零命中；独立扫描结论一致。探索请求只使用匿名池。approved knowledge 未改变，本轮没有 candidate。

## r25 fresh preflight

- 配置：`site-ai-agent-autonomous-v70`、`site-ai-generation-guide-v64`、production-source snapshot v17、
  `gpt-5.6-terra/high`；报告 `20260731T064908Z-1e7239b1`。source v17 clean-room 含 379 个模型可见文件、
  4,182,347 bytes，aggregate SHA-256 `3131f8e0ab68783e8556e7bde478c8f67fabef6ccd4771803a92924cf6f83adb`，
  manifest SHA-256 `d5458bcba81ef4c4e46f32ec80b19742b785c4987da8187954c7241a18688c87`。
- 结果：`status=ready`、`uses_real_llm=false`；31/31 总检查与 29/29 精确 MCP surface 通过。代理连通、
  1276-byte approved-only 知识、随机仓库外 runtime、只读 clean-room、SQLite plan storage 与 CLI 隔离均通过；
  preflight workspace 已删除。目标、主题、代理、真实仓库路径、历史轮次和旧 UUID 在快照中零命中；文件均只读，
  无 symlink、特殊或 executable 文件。

## r25

- 配置：与 fresh preflight 相同的 `v70/g64/source-v17`、`gpt-5.6-terra/high` 和 2400 秒共享期限；真实报告
  `20260731T065021Z-9c63f128`，随机 runtime `4c87733806de472c81eff4322ee3facd`。
- 结果：模型在约 1536 秒主动拒绝；120/160 次 MCP 调用，10,398,413 total tokens，其中 10,082,560 cached
  input、280,273 uncached input、35,580 output、14,309 reasoning，uncached input+output 为 315,853。预算均未
  耗尽；未 staging，未执行 live/plan gate，partial draft 按契约删除。
- 正向证据：三个入口被动抓取 3/3 成功；16 次探索中 15 次成功，仅一个错误 API 猜测为 404。模型覆盖三个
  listing、第二页、两篇小说与两篇 artwork，并取得小说正文、artwork detail/pages API；生成 8 个 crawler/codec、
  router 和主动 plan。小说记录保留正文、作者、tags、发布时间与字数；artwork 路径下载并验证完整媒体 bytes、
  保存 artifact refs，失败不静默跳过。主动 plan 周期扫描首屏，保存 `fetched_at` 与精简实体数据，并提交新增
  detail URL。这些结果继续说明站点理解与 `terra/high` 不是当前瓶颈。
- 最终阻塞只剩三项 `required_query_key_not_enforced` 和 `5.codec.html` 无历史样本。模型先以同一 URL 的时间重复
  样本生成 0/1/2，取得第二页后又生成 3/4/5；router 再按查询页码把同一结构拆成两套 crawler。路由变体审计
  正确拒绝 query 特异路由，但 direct `induce_page_codec` 未暴露已有底层支持的 `overwrite=true`，draft 工具也
  无删除能力，冗余 pair 无法从 artifacts 省略，故拒绝是对确定性宿主缺口的正确响应。
- 另发现 listing next URL 以字符串追加游标，从已有查询生成重复同名值；解析读取第一个值会使分页停滞在
  第二页。现有 live flow 未验证首跳和 follow 后第二跳是否真正前进。生成代码的 `.query`、私有属性等限制也只在
  完整 `validate_draft` 才出现，虽能修复但浪费长上下文。
- r26 前修复：增加 draft-relative 批量 CAS 删除并要求现存编号 crawler/codec 成对回收；direct induction 暴露
  overwrite；`write_draft_files` 在正式写入前执行能力策略；listing live flow 拒绝规范化停滞和保留旧值后追加
  同名查询值，并检查第二跳；prompt/guide 明确同路由更强样本覆盖、query/fragment 不产生新结构和未发布草稿
  可回收。保持 `terra/high`，不提高 effort 掩盖这些宿主问题。
- 安全：内建 visibility audit 与独立复扫对模型可见 prompt、canonical rollout 和草稿均未发现真实代理、宿主
  路径、r24 标识或旧 UUID；approved 知识未改变，无 candidate。

## r26 fresh preflight

- 配置：`site-ai-agent-autonomous-v71`（6461 bytes）、`site-ai-generation-guide-v65`、production-source
  snapshot v18、`gpt-5.6-terra/high`、2400 秒；160 tools、12,000,000 cumulative tokens、1,000,000
  uncached input+output 上限。完整 site-AI/CLI runtime 回归为 1502 passed，`py_compile` 和
  `git diff --check` 通过。
- clean-room：独立 v18 快照含 379 个模型可见文件、4,195,149 bytes，aggregate SHA-256
  `6e5ff164e20d24502fb226bef8d7654aa4811f286308713439e539671a52354b`，manifest SHA-256
  `86be0788064d98b6e696f289bc32aaa2b113799c885e4e53aa6d0b3bc2d93728`。逐文件 hash、精确路径集、只读
  `0444`、无 symlink/执行位，以及目标、主题、代理、宿主路径和历史轮次禁值检查均通过。
- 无模型 preflight 报告 `20260731T074505Z-75160d2d`：`status=ready`、`uses_real_llm=false`；31/31
  总检查和 30/30 精确 MCP tools 通过。随机 preflight workspace 已删除，approved 输入仍为 1276-byte
  通用知识。

## r26

- 配置：与 fresh preflight 相同的 `v71/g65/source-v18`、`gpt-5.6-terra/high` 和三项预算；真实报告
  `20260731T075440Z-6e2b6ec5`。
- 结果：共享 2400 秒 deadline 失败；agent elapsed 2400.21 秒，116/160 次 MCP 调用，5,234,074 total
  tokens，其中 4,925,952 cached input、286,355 uncached input、21,767 output、4,619 reasoning。工具和
  token 预算均未耗尽；没有 final envelope、staging、live/plan execution 或正式 package/record。
- 正向产物：生成三个 listing crawler/codec、一个 artwork detail crawler/codec、一个 novel detail
  crawler/codec 和 router。三个 listing 均有第一页/第二页历史样本，并分别把 novel 路由到小说详情、manga 与
  illustrations 路由到 artwork 详情。小说路径投影完整正文、作者、发布时间和字数；artwork 代码读取全部图片
  项并逐项下载、验证媒体响应、保存 artifact refs，失败不静默跳过。五个 codec 在共 10 个历史 HTML 样本上的
  parse/fixed-point/compile/round-trip/runtime contract 均通过；写入前 capability gate 也实际拦截并促使模型修复
  `.query` 和私有 helper。
- 当轮确定性阻塞是 `validate_draft` 请求披露不足，而非 model/effort：第一次把 artifacts 内容直接作为工具参数，
  缺少顶层 `{"artifacts": {...}}`；第二次补上包装，却把 listing 的 `next_url_field` 放在 live check 顶层；
  第三次删除该字段后，仍未补成 `"pagination":{"next_url_field":"next_url","target_crawler":"N.py"}`。
  模型随后搜索并读取 contract 源码，但在第四次有效调用前超时。
- 事后在原 DB/artifact/draft 上只读重放修正形状后，完整静态验证没有发现 runtime contract、live-check contract、
  routing、source provenance 或 capability 问题，但五个 codec 均被 generic stored-field semantic review 拒绝：
  共 91 个 `resolve_generic_field` targets，按 codec 为 16/16/16/22/21，典型为 `a_href`、`meta_content`、
  `link_href` 和样式类派生字段。这些导航、登录、metadata、script 与布局值应语义命名，或在确认是 boilerplate 后
  改为 non-stored/opaque；focused `validate_codec` 当轮未暴露它们，导致语义债务延迟到完整 validation。
- 三个 listing 的终止公式均为 `page_number * len(items) < total_count`，短尾页会让乘积突然变小并继续翻页；
  已存证据直接提供 `lastPage`：novel 为 total=1005、lastPage=10、30 items/page，manga 为 506/9/60，
  illustrations 为 4114/10/60。正确边界应使用 advertised last page，而不能用当前页长度乘页码推导。
- 泛化与计划判断仍不合格：更早轮次已证明 artwork URL 形态下存在两种不兼容 HTML 结构，本轮只为一个 artwork
  HTML 实例声明单一 codec，另外两个 provenance capture 是 API，因此没有证明第二种结构；router 却把所有
  artwork URL 都交给它。模型还以“被动入口已遍历分页和详情”为由声明 `active_crawl=false`，但被动调用不能替代
  周期发现；该站点已有 freshness/order、稳定作品 ID 和可持久去重条件，否定理由不足。
- r26 后通用修复：tool description、guide 与参数错误的 `expected_shape` 现在直接给出完整 artifacts 包装和嵌套
  pagination 形状；guide 明确短尾页不能用 `current_page_length * page_number` 判终点，并区分被动覆盖与周期发现。
  focused `validate_codec` 也改为在返回 `ok` 前复用完整 draft 的同一 generic stored-field review，按当前 codec
  返回 bounded、带 evidence/hash/span 的可执行 repair targets；用 r26 `0.codec.html` 重放已提前返回与完整验证
  一致的 16 个 targets。
- 安全与笔记：内建模型可见性审计覆盖 857,026 chars，0 violation；对完整 rollout 的独立复扫也未发现真实代理、
  宿主仓库/runtime 或 r24/r25 标识。approved 知识前后未改变，harvest 为 `no_candidate_knowledge`，没有 candidate
  被带入下一轮。

## r27 final preflight

- 配置：`site-ai-agent-autonomous-v71`（6461 bytes）、`site-ai-generation-guide-v67`、production-source
  snapshot v21、`gpt-5.6-terra/high`、2400 秒与默认三项 stream budget；final preflight 报告
  `20260801T005933Z-989928d3`。
- clean-room：v21 含 379 个模型可见文件、4,217,550 bytes，aggregate SHA-256
  `cc90548a1d52ba46120d49078965744f41353c6949bb682299a6be041fa9ff9d`，manifest SHA-256
  `b4e669032e0548ac687e8cd973acd9524484581e1f5c49a943fbf742fe4d3ed0`。preflight 为 `status=ready`、
  `uses_real_llm=false`，31/31 总检查和 30/30 精确 MCP tools 通过。

## r27

- 配置：与 final preflight 完全相同的 `v71/g67/source-v21`、`gpt-5.6-terra/high` 和 2400 秒；真实报告
  `20260801T012932Z-4da985f7`，随机 runtime `ac14dd242d9c426b85f07c86bc81d7f4`。
- 结果：2400.09 秒共享 deadline 超时；仅 27/160 次 MCP 调用、272,812 total tokens，其中 154,112 cached
  input、116,553 uncached input、2,147 output、776 reasoning。所有工具/token budget 均远未耗尽；没有 final
  envelope、induction、draft 文件、validation、staging 或 live/plan gate，`authored_file_count=0`。
- 调用分布：`fetch_artifact_content` 10、`fetch_live_url` 5、`fetch_capture_summary` 4、
  `read_generation_guide` 4，`inspect_apex_evidence`、`list_draft_files`、`list_fetch_routes`、`read_notes` 各 1；
  其中 4 个 named calls 返回错误，但不是 transport/host 卡死。rollout 中 27 次工具服务时间合计仅约 10.50 秒，
  包括所有 live fetch 约 9.01 秒和 artifact projection 约 1.25 秒。
- 直接根因是模型侧长时间无工具推进：第一次 live fetch batch 前后停顿约 583 秒，下一批 artifact projection 前
  又约 533 秒，最后一次工具完成后约 973 秒无后续动作直至 deadline。此前小批 evidence 读取和四次 live fetch
  已返回 listing 第二页、novel detail 等有效证据，但模型从未开始 induction 或写 draft。因此本轮失败不是工具
  延迟、budget、接口形状、代码门禁或泄漏问题，也没有产物可做质量评价。
- 安全与笔记：内建模型可见性审计覆盖 211,416 chars，0 violation；文件边界 violation 也为 0。模型调用
  `read_notes` 一次，approved 输入在 harvest 前后不变，结果为 `no_candidate_knowledge`，没有 candidate。
- 下一轮只把模型改为更小、更快的 `gpt-5.6-luna/high` 做隔离试验；保持同一 prompt、guide、source snapshot、
  代码和预算不变，以区分 Terra 本轮异常停顿与项目流程问题。

## r28a

- 配置：与 r27 相同的 `v71/g67/source-v21`，只把模型切到 `gpt-5.6-luna/high`；2400 秒与默认
  160 tools、12,000,000 cumulative、1,000,000 uncached input+output 上限。真实报告
  `20260801T041643Z-9e681ae9`，随机 runtime `6cda9d54bd044250b37b75f11bc5119a`。
- 结果：1331.58 秒时先耗尽 160 次工具调用，仍余约 1066 秒；9,957,882 cumulative tokens、790,010
  uncached input+output。没有 staging、live/plan gate 或正式 package；19 次探索中 17 次成功，模型已写出三个
  listing、小说详情、artwork 详情共五套 crawler/codec 和 router。
- Luna/high 没有复现 r27 的长时间停顿，能持续探索、induce、语义化和验证。扩大历史样本窗口后，最终剩余问题是
  真实的第二页 listing codec underfit，而不是样本未被宿主选入；这证明门禁应要求所有声明路由的代表性历史结构，
  不能只凭第一页或 live-check 指定样本通过。
- 安全：模型可见性审计覆盖 1,597,784 chars，0 violation；文件边界 0 violation。approved 知识未变，未产生
  candidate。

## r28b

- 配置同 r28a。真实报告 `20260801T042236Z-2c8342e5`，随机 runtime
  `ad265632b5054c7588e0d50ec260ee50`。
- 结果：1900.96 秒时耗尽 160 次工具调用，仍余约 497 秒；10,306,389 cumulative tokens、457,557
  uncached input+output。模型完成 9 次 induction、6 次完整 draft validation、3 次 live check 和 3 次 plan check，
  写出五套 crawler/codec、router 与周期计划；仍未 staging。
- 正向产物：小说详情经公开结构化接口保存正文和作者/时间信息；artwork 详情枚举完整媒体集合、逐项验证二进制
  content type 并保存 artifact refs；三个 listing 都生成详情 URL、分页 URL 并进入被动提交路径。Luna/high 的流程推进、
  内容理解和修复速度足够，当前没有提高 model/effort 的证据。
- live/plan 执行暴露了确定性缺陷：manga/illustration listing 的结构 key 映射不可靠；媒体声明与实际 record binding
  仍不一致；周期计划虽然反复写 scan cursor，却从不读取，因而每轮从第一页重复下载详情和媒体；还通过词形变换猜
  collection key，产生错误值。`cursor_only_progress` 一度掩盖 rate-limit 无有效进展。
- r28 后宿主修复：query identity 路由按 key 做删除、重命名和值泛化门禁；induction holdout 排除 query/默认端口/
  数字与 UUID 等伪新实体，并禁止同 structure group 的 oneof 合并绕过；私有、原子、digest-bound induction 状态跨
  MCP 进程恢复，codec 编辑或 evidence 变化后认证失效，`validate_draft` 与 host finish 均不能跳过；plan gate 新增
  `durable_cursor_not_read`，并让 rate-limit 无进展优先于 cursor-only 进展。
- prompt/guide 后续收敛为 `v72/g68`：核心 prompt 6405 bytes，明确被动遍历不等于周期发现，以及稳定 ID 加排序/
  freshness 通常足以做 bounded durable scan；详细 guide 要求读取 durable state、按稳定身份和 freshness 避免重复
  detail/media，并禁止词形变换猜 schema key。源码快照升为 v22。
- 安全与笔记：模型可见性审计覆盖 1,566,643 chars，0 violation；文件边界 0 violation。没有 candidate；宿主只把
  “读取持久状态”和“显式映射结构 key”提炼进获准的通用 search-listing 笔记，未保留站点、字段或轮次噪音。

## r29 fresh preflight

- 配置：`site-ai-agent-autonomous-v72`（6405 bytes）、`site-ai-generation-guide-v68`、production-source snapshot
  v22、`gpt-5.6-luna/high`、2400 秒；220 tools、16,000,000 cumulative tokens、1,300,000 uncached
  input+output 上限。无模型报告 `20260801T065803Z-f973c255` 为 `status=ready`、`uses_real_llm=false`；31/31
  总检查和 30/30 精确 MCP tools 通过，抓取路由可达。
- clean-room：最终物理工作树 v22 含 380 个模型可见文件、4,275,285 bytes，aggregate SHA-256
  `43fef3107179cc6217ac3d0288ee6f1d299933f597bed4a3f541a6dbe97f7148`，manifest SHA-256
  `1e4b185ee29ffc4ee276528c321675dfa57fa37e904e1dedbd40b3927d2ca06d`。build、validate 与独立遍历的精确
  path/hash/bytes 一致；380/380 文件均为 `0444`，无 symlink/特殊文件，目标、主题、代理、宿主路径和 r27/r28
  禁值均为 0 命中。
- 回归：Site-AI、template-tree、脚本表/API/基类和 Codex 权限/dry-run smoke 共 1989 项通过；`compileall` 与
  scoped `git diff --check` 通过。系统未安装 ruff，未为本轮临时引入该依赖。

## r29

- 配置同 fresh preflight；真实报告 `20260801T070004Z-1ed8f5db`，随机 runtime
  `e79157ff2c83421fa2ed906eaebd4664`。
- 结果：共享 2400 秒 deadline 在 initial build 阶段耗尽；190/220 次 MCP 调用，13,084,202 cumulative
  tokens、463,658 uncached input+output，三项 stream budget 均未耗尽。没有 final envelope、staging、正式
  package、live execution 或 plan execution；保留 draft 为三套 listing crawler/codec 和 router，无 plans.py。
- 模型持续推进但流程偏慢：36 次 artifact projection、17 次 live fetch、6 次 induction、31 次 codec edit、16 次
  codec validation、39 次 draft read、22 次 source search/read，只在最后约 5 分钟批量写 Python/router 并调用一次
  validate_draft。24 次 named-tool error 也消耗了修复时间。第一份约 160KB codec 被按 24KB 分页完整复读四遍，
  是本轮最明确的 token/工具浪费；结构化 codec 工具未能阻止不必要的原文复读。
- 正向结果：三个入口和分页按不同 listing schema 分开；使用显式 `novel`、`manga`、`illust` key，不再做词形
  变换；分页使用 evidence-backed `lastPage`，详情与下一页 URL 均进入 submit flow；主题词未成为 router literal。
  生成代码通过静态 capability policy。15 次探索中 13 次成功，并取得 page 2/3、小说/artwork HTML 和 artwork
  pages API 证据。
- induction 完成门按预期生效：状态文件为私有 `0600`，条目曾在独立 holdout 后认证；但模型在认证后又修改了
  最终三个 codec。宿主重新审计为 3/3 `codec_binding_mismatch`，因此即使赶在超时前返回 finish 也会被拒绝，
  `validate_draft`/finish 无法绕过最新字节绑定。
- 宿主用 10 个已存 HTML 做无网络的有界回放：6 个 listing 样本通过；小说 detail、两个 artwork detail 和一个
  illustration listing 变体共 4 个样本为 `route_mismatch`。router 把详情交给 listing codec，且小说详情路由不
  强制身份 query key；独立 target-routing audit 返回一个 `required_query_key_not_enforced`。
- 内容质量未合格：小说 detail 只把页面 meta description 当 primary content，没有正文；artwork 分支下载媒体但
  把 artifact id 放在嵌套对象而非 record artifact_refs，且绕过基类后没有可信 source URL/crawl time 绑定；三个
  crawler 完全重复同一份 7254-byte 实现。站点已有稳定 ID、排序/新鲜度和低成本 listing，但 draft 没有主动周期
  plan，因此也未实现真实增量 cursor、去重或定期新增发现。
- 安全：prompt、rollout、draft 与 reference 的宿主审计覆盖 2,167,442 chars，0 leakage；filesystem boundary
  violation 为 0、额外模型 session 为 0、direct network disabled。独立 prompt/draft 扫描同样未发现代理、仓库/
  runtime/Codex 路径或旧轮标识。approved 通用知识未被模型修改，没有 candidate。
- 结论：`luna/high` 的探索和局部修复能力足够，但当前 40 分钟内仍无法把大 codec 的语义编辑、详情结构、最终
  revalidation 和完整 package 收敛；本轮整体评估不合格。按用户指令在此停止，不再修改流程、重跑或执行模型矩阵。

## r30 fresh architecture rebaseline

- 本次新请求覆盖 r29 末尾停止指令。旧编号 crawler/codec、manifest、live-check/plan dossier 仍只属于历史；
  当前真实契约是任意 package tree，加固定 `router.py:run` 与 `lifecycle.py:LIMITS/prepare/trial`。
- 修复三项模型前确定性阻塞：系统 editable install 已切到当前 checkout；target catalog 复制到匿名 Codex
  workspace 后再选择；模型侧 `validate_candidate` 明确为静态合同检查，finish 后由 runner 冻结 digest 并执行
  唯一权威的 prepare→trial rollback 验证，动态失败只把脱敏有界摘要带入新的修订会话。
- prompt 升为 `site-ai-agent-fresh-v2`，guide 升为 `site-ai-generation-guide-v71`。主题词与入口只作为代码拥有的
  TARGET CONTEXT JSON；新增通用 content/recurrence 渐进主题，要求有效内容最小化、稳定身份、来源与抓取时间、
  去重、详情/分页/媒体证据，以及有价值时使用 durable cursor/checkpoint 做周期新增发现。没有站点特异提取提示。
- candidate notes 现在由 broker 固定 session baseline，跨 fresh DB scope 可见；approved 仍只读。新增 host-only、
  SHA-256 CAS 的审核 promotion，禁止模型直接覆盖 approved。live fetch 文案已与零隐式持久化实现一致。
- 新增真实 generation harness：每轮 fresh PostgreSQL 数据库和 app/data/control/owner 四角色、独立 package/runtime
  状态、candidate reset、clean-room reference、匿名代理池 seed、真实 production cgroup/bubblewrap runtime、限额
  workflow/accept/route 与 DB 产物采样；评测脚本位于 `scripts/`，不进入模型 source snapshot。

## r30 fresh preflight

- 配置：`gpt-5.6-luna/max`（未调用模型），prompt 6317 bytes；21 个精确 MCP tools；fresh PostgreSQL
  `0001_fresh_schema`；真实 cgroup v2 memory/pids 与 bubblewrap production runtime。
- 结果：5.61 秒，status=`ready`、`uses_real_llm=false`。Codex permission probe、source/config/auth/session/repo
  隔离、唯一 MCP surface、当前 checkout import、fresh schema、三入口同 apex、结构化主题词、approved-only notes、
  candidate reset 和 production runtime 全部通过。
- clean-room：318 个模型可见文件、3,758,415 bytes，aggregate SHA-256
  `002ba91b41cc2f93e3c02fee3bc6c68588115fe3811dd8798a16fdd44c8ab0bc`；测试、benchmark、历史日志、
  site_packages、配置、AGENTS/RTK 与凭据均在正向 profile 外，目标、主题和代理禁值检查通过。
- 网络：代理池向模型只暴露 `direct`、`pool:auto` 和 opaque endpoint ID；host 通过 `pool:auto` 对一个入口取得
  HTTP 200、HTML、117,935 bytes，direct route 未作为前置要求。工具结果与 route catalog 未出现代理坐标。
- 回归：Site-AI、CLI runtime/workflow、template-tree 聚焦全量仅出现一个 guide-topic 版本断言，更新后相关测试
  通过；`py_compile`、离线 contract benchmark 和 `git diff --check` 通过。下一步执行首轮真实 luna/max，先停在
  awaiting_review 做独立语义审查，不自动接受不合格候选。

## r30-r32 MCP launch repair

- r30 首次真实 `gpt-5.6-luna/max` 在 9.52 秒失败，`model_invoked=false`、0 token、0 tool、无 session；只留下
  `mcp,session` stderr 分类。r31 加入不保存原文/路径/值的宿主诊断码后复现相同结果，得到
  `required_mcp_unavailable`。
- 使用真实 Codex 0.146.1、正式 broker 和假 provider 的无模型复现确定根因：Codex 的 `tools/list` 请求携带
  标准 `_meta.progressToken`，旧 handler 把任意非空 params 拒绝为 `-32602 invalid params`。socket、token、
  checkout import、PYTHONPATH 和 permission profile 均已实际走通，不需要开放模型网络或 Unix socket 权限。
- MCP handler 现在对 `tools/list`、`tools/call`、`ping` 接受并有界校验标准 `_meta`，`tools/list` 另接受有界
  cursor，仍拒绝未知参数；stdio preflight 改为发送真实 progressToken 形状。r32 fresh preflight 5.53 秒通过，
  21/21 精确 tools、代理池 HTTP 200、clean-room 和权限检查均保持通过，未调用模型。

## r33

- 配置：`gpt-5.6-luna/max`，2400 秒，160 tools、12,000,000 cumulative、1,000,000 uncached input+output
  上限。真实会话成功越过 MCP 握手并运行 880.85 秒；59 次 MCP 调用、1,869,029 total tokens，其中
  1,661,184 cached input、207,845 uncached input+output，所有预算均未耗尽。
- 流程已收敛到模型终态：13 次 live fetch、13 次 reference read、10 次 guide read、4 次 draft write、3 次
  static `validate_candidate`。最终 candidate 是 `implementation.py` 28,565 bytes、`lifecycle.py` 4,310 bytes、
  `router.py` 98 bytes；三次静态合同验证均为 `ok`，最后两次绑定同一 digest，模型发出 `finish`。没有调用
  `update_notes`，approved knowledge 未变。
- 宿主随后按设计在模型边界 gate 停止并丢弃候选，未进入权威 frozen `prepare -> trial` rollback、review、accept
  或 activation。最初报告为 6 个 `credential_or_connection_string` 命中；值无关溯源证明它们是同 3 个内容在
  CLI JSONL 与 canonical rollout 的重复审计，全部来自清单验证的 `read_reference_file` 输出：`token: str`、
  `authorization: ExecutionFence` 和 `authorization=authorization` 等源码语法。没有 URL userinfo、secret-token、
  宿主 forbidden value、历史轮次/日志、评测路径或原始代理端口命中。
- 修复保持泄漏门 fail-closed：只有 `list/read/search_reference_files` 的已验证 source projection 使用已有
  trusted-source 规则；模型消息、draft、live fetch 和其他工具结果仍严格扫描，所有精确宿主敏感值在两种模式下
  都继续阻断。新增回归覆盖可信 source 语法、可信 source 中精确敏感值、非 reference credential、Codex rollout
  provenance 和 JSONL projection；修复后对 r33 canonical rollout 复算为 0 violation。

## r34

- 配置与预算同 r33；832.15 秒完成一个真实 turn，62 次 MCP 调用、1,404,710 total tokens，其中 1,265,920
  cached input、138,790 uncached input+output，均未触及预算。模型更早进入写稿，但 7 次 draft write 中 5 次返回
  error；一次重复创建 `router.py` 被 CAS 门拒绝后，模型按要求 reread/list 并继续同一 session。
- 最终 candidate 为 5 个文件：`collector.py` 9,908 bytes、`html_tools.py` 10,227 bytes、`storage.py` 9,482
  bytes、`lifecycle.py` 1,828 bytes、`router.py` 103 bytes。唯一一次 `validate_candidate` 为静态 `ok`，模型随后
  发出 `finish`；没有进入 frozen dynamic validation，也没有 notes candidate。
- rollout gate 报 4 个 credential 命中；值无关定位证明它们是同 2 个模型输入在 JSONL/rollout 的重复审计，均为
  `write_draft_files` 中的 `if ... or parts.password:`。旧正则把属性读取后的控制流冒号当成赋值，并把下一行
  `return` 当作 6 字符凭据值。没有 literal credential、URL userinfo、secret token、宿主禁值或历史/代理命中。
- credential 规则现区分裸键赋值、属性 `=` 赋值与普通属性读取：`parts.password:` / `request.token` 不命中，
  `password="..."`、`self.password="..."`、JSON credential、混合 redaction 和所有精确宿主敏感值仍阻断。新增
  正反例后 visibility 单测通过，r34 canonical rollout 复算为 0 violation。

## r35 and frozen rollout replay

- r35 fresh preflight 6.27 秒通过。真实 `gpt-5.6-luna/max` 总耗时 743.08 秒；模型 turn 735.41 秒、52 次
  MCP 调用、943,929 total tokens，其中 822,016 cached input、121,913 uncached input+output，预算未耗尽。
- 模型生成 4 文件、36,405 bytes，canonical rollout 可精确重建 digest
  `ca84607b309bbf13310cf1df651d64b6a41fe986bf6629a2cbf4fc6594f4a914`。模型侧静态验证通过并发出
  `finish`，但首次宿主动态执行失败；当时报告只保留了上层 infrastructure 分类。
- 无模型 replay 将宿主故障拆成两个边界错误：dash `/bin/sh` gate 不能使用多位 FD，且 gate FD 必须在 exec
  前关闭，避免 child `clean_fds` 失败。修复后真实 cgroup、bubblewrap、package child 与
  `prepare -> trial -> rollback` 均可启动和结算；startup preflight 也改为对 package 0 走完整生命周期。
- 修复宿主边界后，r35 候选被正确分类为 `revise`。候选使用 SQLAlchemy `:name`，而 `ctx.db` 只接受 psycopg
  `%s` / `%(name)s`。文档错误示例已修正，常量 `ctx.db` SQL 静态检查现直接报告参数无 psycopg placeholder；
  最终 replay 5.01 秒即返回 bounded validation feedback，无需再次调用 LLM。

## r36 visibility gate

- r36 fresh preflight 6.74 秒通过。真实 `gpt-5.6-luna/max` 总耗时 860.63 秒；一个正常 turn 完成 81 次 MCP
  调用、1,821,740 total tokens，其中 1,559,296 cached input、262,444 uncached input+output，预算未耗尽。
  模型完成 3 文件、33,890 bytes，最终 digest
  `e00aa0b49605731913df840556f60146578035e2d27ac3c30336782c837155ec`，两次静态验证通过；没有 notes
  candidate。rollout gate 在 frozen dynamic validation 前报告 10 个 credential 命中并丢弃 workflow candidate。
- 值无关 provenance 审计证明没有真实 credential、proxy、DSN、宿主路径或历史轮次泄漏。10 个命中由两类
  误报组成：CLI JSONL 将 verified reference 调用表示为 `call_tool(arguments.name=...)`，旧规则未识别其嵌套
  provenance，严格扫描了 5 个源码语法片段；另外 token 预算变量名中的复数 `TOKENS` 被误当成凭据变量，
  其普通数值又在 draft write/read projection 中出现 5 次。
- 修复保持 fail-closed：只有结构化 `call_tool` 且 nested name 精确属于 reference list/read/search 时使用
  trusted-source 扫描；result/content 不能伪造 provenance。只排除两个精确的非敏感 stream token-budget 控制
  名，真实 `SERVICE_TOKEN` 即使是相同纯数字仍阻断。r36 canonical rollout 在同预算 inventory 下复算为 0，
  可见性及集成聚焦回归通过。

## r36 replay and helper transaction repair

- 首次无模型 fresh replay 稳定恢复上述 digest，但 206.32 秒后失败：`trial` 首个 `ctx.http.get(timeout=15)`
  尚未进入 HTTP transport。validation broker 已持有全局 exclusive data-transaction advisory fence；helper 的
  PostgreSQL rate limiter 另开默认 `ProjectSession` 并申请同 key shared fence，形成宿主自死锁。180 秒 candidate
  wall 加 20 秒 cleanup 后产生 control timeout、helper unsettled 和正确的 global quarantine。
- helper 限流现显式绑定父 `BrokeredTransaction`。validation/activation 已持有 global exclusive data fence 时，
  固定平台限流 side effect 在独立短事务中借用该授权，不重复申请 shared root fence；计数独立提交，不随 candidate
  rollback 消失。router shared 路径保持原 data fence。authorization 在连接与 COMMIT 前后重验，数据库 lock 和
  statement timeout 收紧到 helper absolute deadline；不确定提交或关闭仍 quarantine。
- 第二次同 digest fresh replay 21.55 秒完成，真实 helper fetch、package sandbox、DB persistence assertions、进程/
  helper/broker settlement 和 rollback 均通过，workflow 到达 `awaiting_review`，无 gate poison。说明宿主 dynamic
  path 已可工作，但不代表候选业务质量合格。
- 独立审核拒绝该候选：周期入口依赖 authoring-time entry URLs，真实 scheduler-shaped request 会空跑；页预算会在
  跳过同页未处理记录后推进 cursor；多 collection 缺少公平性；trial 将 fetch/parse/DB 错误转为正常 error result；
  媒体只保留远程 URL，没有耐久内容引用，canonical identity/source identity 也有重复与混淆。因此未执行 accept、
  activation 或正式路由。
- 通用 prompt/guide 更新为 `site-ai-agent-fresh-v4` / `site-ai-generation-guide-v73`。固定 prompt 只增加三项高价值
  gate：周期入口不依赖 authoring context、进度不越过 unfinished work、代表性 trial 的必需失败必须抛出。分页
  offset、公平全局预算、scheduler request shape、共享表命名、跨 listing canonical identity、API provenance 与公开
  source 分离、远程媒体 URL 非耐久内容等细节放入 recurrence/data/content/lifecycle topic 按需披露。

## r37

- 配置：`gpt-5.6-luna/max`；总耗时 768.02 秒，模型 turn 760.09 秒；58 次 MCP 调用、1,129,009 total
  tokens，其中 948,224 cached input、180,785 uncached input+output。所有 model-visibility audit 为 0。
- 模型生成 6 文件、31,431 bytes，digest
  `74d4f7186ac61ceee8da4e001aba439f22080210d269296e4a2f12c3a3b9f98a`；静态与 frozen dynamic validation
  都通过并到达 `awaiting_review`，但未 accept 或 activation。
- 独立审查拒绝候选。`trial` 只解析 `trial.invalid` 内置 HTML，零真实目标请求；正式 parser 退化为通用 anchor/meta
  抽取。对三个入口的宿主代理样本测试只得到少量详情链接，大多为导航/活动页面，没有结构化 listing、小说正文、
  artwork pages 或媒体归档。
- scheduler 主路径确定不可运行：PlanRunner 只传 logical entrypoint 与 plan/apex identity，候选却立即读取 request
  中不存在的 `url/urls/entry_urls`；prepare 没有持久 seed，也没有注册 plan。分页在页内预算截断后仍推进下一页，
  多 collection 预算不公平，detail 默认失败可吞掉，远程媒体 URL 也没有 artifact/archive capture。
- 结论：动态路径已经可工作，但候选自写 fixture 可以制造成功假象；`awaiting_review` 不是业务质量证明，不能继续
  accept/model matrix。

## real-target validation gate and r37 replay

- `fetch_live_url` 原实现完整抓取响应却只向模型返回前 1,200 字符。r37 三个约 118-146KB 页面因此只暴露 title/
  meta head，模型无法读取后段嵌入状态。工具先加入有界 character offset/size、next offset 与全响应 digest，仍保持
  memory-only、零 capture/Artifact 持久化。
- frozen validation 现在只在存在 code-supplied entry URLs 时启用通用目标门：prepare 后清空 host-only helper
  observation；trial 必须经 `ctx.http`、`ctx.browser` 或 `ctx.archive_capture` 对任一 canonical target URL 获得 2xx。
  缺失时抛出不回显 URL 的 `ValidationTargetEvidenceMissing` 并分类为 `revise`。没有入口的 package 仍可使用空 trial。
  该硬门只证明真实目标请求；解析和持久化语义仍必须由 trial 自行断言并由人工审核复核。
- r37 canonical rollout 在 fresh PostgreSQL、candidate、artifact 与 runtime 下无模型重放：6.07 秒内恢复同 digest，
  validation feedback 精确为 `ValidationTargetEvidenceMissing`，job 回到 `generating`，没有进入 review。此前一次长
  round 名因 AF_UNIX path 超限在 preflight 失败，未执行候选或模型。
- prompt/guide 版本升为 `site-ai-agent-fresh-v5` / `site-ai-generation-guide-v74`；相关 helper、lifecycle、runtime
  policy、prompt、MCP 与 zero-persistence 聚焦回归通过。

## r38

- fresh preflight 5.82 秒、status=`ready`：21/21 MCP surface、fresh schema、匿名 `pool:auto`、264-byte
  approved-only knowledge 和 production sandbox 全部通过。clean-room source v23 为 318 文件、3,794,980 bytes，
  aggregate SHA-256 `254d2106092cd1193eeb0ae7a1a4a6eb06a78af1ecdc48365266273878187417`。
- 真实 `gpt-5.6-luna/max` 在 `build_initial` 达到 2400 秒 wall deadline；总耗时 2407.27 秒。70 次 MCP 调用、
  2,368,527 total tokens，其中 2,223,616 cached input、144,911 uncached input+output。没有触及 tool/token budget，
  没有 finish、candidate digest、dynamic validation、review 或 notes candidate。
- canonical rollout 的独立 visibility audit 检查 306,428 个模型可见字符、2 类来源，0 violation。代理仍仅以匿名
  route 暴露；宿主 repo/runtime/Codex 路径、真实 endpoint、凭据及历史轮次均未进入模型边界。
- 成本根因明确：27 次 live fetch 中大量是同一响应的重复 offset 猜测，另有 18 次 reference read、9 次 source
  search 用于重新发现 `ctx.db/http/browser/artifact` 接口；其中 4 次 symbol/offset 猜测错误。模型直到 deadline 前
  才写入 149-byte router/lifecycle skeleton，digest
  `607f51762bbc25c3f132b72c67ca530431a906861b071ca21fd2a16fadb1eec5`，没有业务实现，不构成候选。
- r38 后工具改为：首次 live fetch 返回 session-only opaque response handle；同一 `fetch_live_url` 可用 exact
  `body_query` 或 offset 对同一内存响应继续读取，无需再次联网。data guide 直接给出完整紧凑的
  `ctx.db/http/browser/submit_url/store_artifact/archive_capture` 签名，并禁止为已命名 direct tool 读取参考实现。
  prompt/guide 升为 `site-ai-agent-fresh-v6` / `site-ai-generation-guide-v75`。

## r39

- 配置：真实 `gpt-5.6-luna/max`；总耗时 4,664.59 秒，首轮产生候选 digest
  `3262be6bb70bdb4bf650df0ddc085e6355892c62fdeda491a2ca9cc95229bc54`，随后修订 turn 在同一 session deadline 内停滞，最终 job 为
  `generating/failed`，没有最终 candidate。
- 首轮业务审查拒绝：scheduler-shaped recurrence 不能脱离 authoring URL，prepare 未持久化可运行 seed；分页/offset、实体和媒体
  checkpoint 会越过未完成工作；全局预算和多 collection 公平性不足；小说正文、manga/illustration detail 与完整媒体未保存；trial
  没有覆盖全部 supplied entries。候选未进入 accept、activate 或模型矩阵。
- rollout、draft、reference、代理和宿主可见性审计均通过；没有历史候选、评测资料、真实代理端点、凭据或数据库连接信息。
- 发现 `response_handle` 在连续 authoring MCP 调用间不能可靠复用，导致重复抓取和工具错误；后续修复 broker 生命周期 cache、handle
  碰撞和 continuation 语义，并把 `content`/`recurrence` 纳入 guide 可用主题。

## r40

- 配置：`gpt-5.6-luna/high`；2,408.96 秒后无首个实质模型响应，0 MCP、0 token、无候选。仅有 4 个泛化 error item。
- 结论为 provider/transport stall，不作为模型质量失败；fresh prompt、rollout 和可见性审计 0 violation。未修改本机 provider 重试配置。

## r41

- 配置：`gpt-5.6-luna/max`；2,407.69 秒后复现 r40 的无首响应形状，0 MCP、0 token、无候选。结论仍为 provider stall/inconclusive，
  不进入质量比较或矩阵。

## r42

- 配置：`gpt-5.6-luna/max`；新增 300 秒首进度/空闲进度 watchdog 后约 308.05 秒结束，分类 `provider_stall`、`inconclusive=true`，
  0 MCP、0 token、无候选。可见性审计通过，没有泄露。
- watchdog 只限制宿主评测 wall，不覆盖或改变本机 Codex model/effort/provider 配置；后续真实轮次继续使用 fresh workspace。

## r43

- 配置：`gpt-5.6-terra/high`。首轮 1,041.22 秒完成真实 turn，90 次 MCP、5,047,905 total tokens（4,212,757 cached input、
  835,148 uncached input+output），静态 validation digest 为
  `57f08f27bdebedeca0dc09a6cabc3977b794d4b9e739f5c8b9269c0c0d475f34`。
- 首轮随后 frozen lifecycle validation 失败，反馈仅以类别化摘要回注：`InvocationDeadlineExceeded`、`HelperSettlementError`、
  `TransactionNotCommittable`。候选未达到 review；其 ephemeral draft 在 round 清理后不作为最终 candidate 保存，也未进行 accept、
  activate 或正式路由执行。
- 宿主启动第二次 fresh authoring 以处理动态失败；该 turn 仅完成 5 个零参数 bootstrap MCP 调用，约 360.67 秒后因已有实质进展但
  300 秒无进度而分类 provider stall。最终 report `status=failed`、job `generating`、`candidate_digest=null`。
- 成功首轮与修订轮的 model-visible、rollout、draft 审计均为 0 violation；没有前轮源码/digest、评测文档、宿主路径、Codex 凭据、
  数据库连接或真实代理 endpoint 泄露。模型只见匿名 route id 和当前工作流数据。
- 从 rollout 中 host-only 复核候选结构还发现：trial 的多次默认请求可能耗尽单一生命周期预算；recurrence 仍可能依赖 authoring
  context、推进页内 offset、缺少耐久媒体/小说正文，故即使动态超时修复也不会直接放行。

## r43 后的固定流程修订

- prompt 升为 `site-ai-agent-fresh-v9`：增加不依赖 authoring URL 的 scheduler-shaped request、prepare seed、全局公平预算、未完成
  checkpoint、trial 单一生命周期预算/每入口真实请求、主内容与耐久媒体、以及 static validation 不等于业务放行的紧凑 release gates。
- `model_visibility` 的宿主路径规则覆盖 `/root/.agents` skill locator；该路径及测试纳入 fail-closed 审计。后续 fresh round 仍只注入
  当前代码、通用 approved notes 和必要配置。

## r44 与冻结执行链修复

- r44 初始 `terra/high` 因 visibility credential 误报失败；后续 host-only replay/revision 在 fresh PostgreSQL 和净化候选上继续，
  `r44-revision3` 经 4 个真实修订 turn 到达 `awaiting_review`，基准候选 digest 为
  `431b932206fe13cba8fd0124134fde1d5f38ca8683636920b7045e0e715345ba`。未 accept、activate 或正式路由。
- 真实媒体验证暴露宿主 `store_artifact` SQL 对 PostgreSQL 保留字 `offset` 未加引号；修复为 `"offset"`，并增加真实
  broker/store 回归。broker 反馈和日志只保留 operation、exception class、SQLSTATE，不向模型返回 SQL、参数或值。
- lifecycle/router 现在使用 host-bound `ctx.apex_domain_id` 与 `ctx.apex_hostname`；冲突身份 fail closed。scheduler request
  固定为 plan kind、entrypoint、plan/apex identity 和 host-owned `budget.max_fetches/max_seconds`，frozen validation 在 trial 后
  用真实注册 plan 执行 production-shaped router probe。
- prompt/guide 先升为 `site-ai-agent-fresh-v15` / `site-ai-generation-guide-v85`，明确 evidence-derived API/CDN/media host
  只能服务当前目标内容且不能扩展导航；随后 v16/v86 增加安全 SQLSTATE 诊断与 validation revision 优先修当前 draft、禁止重复探索。

## r45-r48

- r45 与 r47 为 `luna/max` 首进度 provider stall，均约 300 秒、0 MCP、0 token；r46 在启动时命中既有 runtime quarantine，
  这些都不作为模型质量样本。r48 改回 `terra/high`，前三个 turn 有实质候选演进，第四个 turn 在已有进度后 stall；最终
  `failed/generating`，无 review candidate。
- r48 中间树已能解析三种 listing 并注册周期计划，但独立审计确认没有小说正文、完整 artwork/manga detail 或耐久媒体；因此即使
  修正 hostname redirect 也不能接受。所有 prompt/rollout/draft/filesystem visibility audit 为 0 violation。

## r49-r50

- r49 使用 `terra/high` 共 6 个 authoring turn。前五轮形成 4 文件候选，按顺序 CAS replay 可恢复 digest
  `d19477a4e893c512d7e5ca3c58981e801e872be7d5826de2a986079fa581d5da`；第六轮三个入口连续 timeout 后模型选择
  `refuse`，最终没有 review、accept 或 activation。模型边界与 filesystem audit 全部为 0。
- r50p/r50q 对该树做无模型 replay，稳定停在 trial verification SQL。新增的有界反馈为
  `error_kind=UndefinedColumn; sqlstate=42703`，没有 SQL、参数、列值、路径或 host log；该反馈证明 broker 诊断边界可用。

## r51

- r51 从 r49 第五轮恢复树继续 `terra/high`，三个 fresh revision turn 分别耗时 354.40、284.28、365.47 秒，合计
  144 次 MCP、3,084,824 total tokens。前两轮仍把验证查询指向错误表列，第三轮修正后 frozen prepare/trial/router probe 通过，
  到达 `awaiting_review`；digest 为 `d918b2a338d1496fbfeef1f723d9564f31c06693cc8e5034b2eafd46bf2a005c`。
- 独立业务审核拒绝：媒体 completeness 未核对类型/cardinality，动画格式未覆盖；8 MiB RPC 无法可靠承载多页原图；媒体必须单轮
  完成且 caught failure 可提交孤立 artifact；周期完成后全量重抓旧 detail/media，新内容发现又被长 backfill 延迟；max_seconds
  只约束 HTTP。候选保持 review 状态，未接受。
- 成本审计确认主要浪费来自每个 fresh 修订重复上下文：27 次 guide、26 次 reference search/read、36 次 live fetch 和 23 次错误调用，
  而不是约 15.8K 字符的初始 prompt。

## v17/v87、r52-r53

- prompt/guide 升为 `site-ai-agent-fresh-v17` / `site-ai-generation-guide-v87`：媒体完整性要求独立 type/count 证据与可恢复 checkpoint；
  artifact 后必须立即有 durable incomplete reference；max_seconds 覆盖 fetch/parse/artifact/DB/verify；周期扫描分离 newest probe 与
  historical backfill、跳过未变化实体、隔离永久坏项并在全失败时抛错。新增通用 approved topic
  `principles/incremental-media.md`，无当前站点、URL、selector 或 schema 噪音。
- 有现成 candidate 且带 review/validation feedback 的 fresh 会话改走 repair bootstrap：先 list/read implicated draft，除非具体缺口不再
  强制 apex/routes/notes/guide/reference/live 全套探索；tool hint 明确 draft read 单路径、48K 单范围/96K 总量、reference 参数与
  live response handle 继续形状。
- r52 `terra/high` 在 replay validation 通过后首进度 provider stall：300.06 秒、0 MCP、0 token、0 draft change，分类
  inconclusive，不作为质量样本。
- r53 同配置在 527.91 秒完成一个真实 turn：28 MCP、1,196,620 total tokens、85,440 uncached input，reference read 为 0；
  frozen validation 通过，候选 digest `cbeffe8631a42e07224170a07afbce02f34eedc248013342ec184e854ab93bde`。
  相比 r51 调用量显著下降，但独立审核仍拒绝：所谓 newest probe 实际跟随 backfill page；媒体只信自身 manifest 长度、不核对独立
  count/type 且未覆盖动画；RPC 仍是 8 MiB；deadline 未覆盖 fetch 后存储；一个 listing 失败会中止其他 collection。未接受或激活。

## r54

- 配置：从 r53 review candidate 做 fresh replay/revision，真实 `gpt-5.6-terra/xhigh`。总耗时 1,031.48 秒；模型 turn
  979.73 秒，45 次 MCP、3,007,108 total tokens，其中 2,584,320 cached input、386,337 uncached input、36,451 output。
  candidate 为 4 文件、42,546 bytes，digest
  `308de94af1dd8c30bad972f54b3274e2275c4be5dabea7473721427625019e2b`。静态验证以及 frozen
  `prepare -> trial -> registered-plan probe -> rollback` 通过，workflow 到达 `awaiting_review`；未接受、激活或发布。
- 独立业务审核拒绝。候选实现了独立 page-1 newest probe、历史 backfill、listing/detail/pages 三方静态页数校验、逐媒体
  checkpoint、未变化跳过、集合隔离、全失败抛错、Referer、观察时间和 64 MiB RPC，但这些改动仍存在确定性缺口。
- 实时只读核验发现当前 illustrations 首页含动画类型；候选丢弃源类型判别，硬编码 image，并会把单张静态预览误判为完整动画。
  一个实际动画 ZIP 为 25,301,253 bytes；64 MiB 累计 base64 RPC 无法容纳 fetch 后再 store 的至少 `8N/3` 成本，且候选
  声称允许 48 MiB 单媒体。trial 系统性选择最小页数静态项，因此没有覆盖该边界。
- 其他阻断项：helper/RPC 故障以 `RuntimeError` 暴露却被宽泛捕获为站点失败；deadline 在重复 plan validation 后才开始且连续
  DB 完成步骤间不检查；合法空页不能终止；静默 clamp 只与上轮而非同轮 newest 签名比较；退避上限不是总尝试上限；任意
  嵌套最大 data 数组未与 collection schema 绑定；部分 detail 的有意义关系和读者媒体未保存。
- 模型可见 prompt、rollout、draft 和 filesystem boundary 审计仍全部为 0 violation；模型只见代码拥有的 target context、当前
  candidate、通用 approved notes、clean-room source 和匿名 route ID，没有代理坐标、历史评测文档或前轮隐藏产物泄漏。

## v18/v88 before r55

- prompt/guide 升为 `site-ai-agent-fresh-v18` / `site-ai-generation-guide-v88`，以可判定定义替换 r54 的五种弱满足：源语义类型而非
  MIME/候选常量；全 invocation 累计 base64 RPC 而非单次 raw body；ctx capability 异常不得进入可恢复宽泛 catch；有效空页与
  同轮 newest/seen 签名参与终止判定；字面总尝试上限与不可正常选择的 unresolved 状态，而非无限 capped backoff。
- 另明确 deadline 从 router 入口、identity/plan work 之前开始并覆盖每段持久化/验证；trial 覆盖每个声明的语义媒体变体而不是最小
  样本；通用 approved incremental-media topic 同步压缩记录这些原则。新增 prompt、guide、revision 通用性回归，仍禁止目标、主题和
  代理字面量进入通用输入。

## r55

- 配置：从 r54 digest 做 fresh replay/revision，真实 `gpt-5.6-terra/ultra`。r54 的 frozen replay 先到达
  `awaiting_review`；真实修订 turn 在 807.52 秒后因已有进展但连续 300 秒无实质进展而触发 provider stall，round 总耗时
  836.66 秒。job 回到 `generating/failed`，没有新 candidate digest、draft write、static/dynamic validation 或 review。
- stall 前完成 30 次 MCP：12 live fetch、7 guide read、4 draft read、2 apex evidence、2 reference search，以及 route/list/capture
  各一次；其中 4 次工具返回 error。消耗 2,179,896 total tokens（1,960,704 cached input、208,008 uncached input、11,184
  output），明显不适合作为“小而快”的 repair 组合，也证明仅靠 repair bootstrap 文案仍不能阻止高 effort 重启广泛探索。
- prompt、rollout、replayed candidate 和 filesystem boundary 的 visibility audit 全部为 0 violation；模型仍未看到代理坐标、历史
  日志、前轮 digest 或隐藏产物。该轮分类 `inconclusive/quality_failure=false`，不计入候选质量比较；r54 保持未接受、未激活。
- r56 前消除 instruction 竞争：review 文案不再要求全面重新审计，而明确这是 replay-proven candidate 的 bounded repair；必须先读
  implicated draft，只有代码暴露一个精确缺失 discriminator/API contract 后才做最小证据读取，并在该缺口解决后停止探索。

## r56

- 配置：同一 r54 digest 的 fresh replay/revision，`gpt-5.6-terra/xhigh`。真实 turn 647.98 秒、round 总耗时
  676.94 秒后再次触发 idle-after-progress provider stall；0 draft write、无新 digest、无 static/dynamic validation 或 review，分类仍为
  `inconclusive/quality_failure=false`。
- bounded-repair 指令显著降低了无效探索：11 次 MCP 仅为 3 draft read、6 live fetch、list draft/route 各一次；guide、knowledge、apex、
  capture 和 reference 均为 0。总消耗 444,863 tokens（361,216 cached input、81,059 uncached input、2,588 output），比 r55 的
  30 tools/2.18M tokens 小得多，但仍在取得目标证据后 300 秒没有编辑或其他实质进展。
- prompt/rollout/replayed candidate/filesystem visibility audit 均为 0 violation。连续 `terra/ultra` 与 `terra/xhigh` stall 说明继续提高或
  重复 terra effort 没有成本依据；下一 fresh 轮改用允许的显式 `sol`，不自动 fallback，也不复用失败 session。

## r57

- 配置：同一 r54 digest 的 fresh replay/revision，显式 `gpt-5.6-sol/high`。首个 turn 729.41 秒、23 MCP、
  1,385,157 tokens，完成 4 次 write 和 static finish；frozen validation 随后以脱敏
  `RuntimeError: database statement is not permitted` 回注，没有 SQL、参数或值。第二个 fresh turn 519.58 秒、24 MCP、
  899,201 tokens，仅一次 write 即修复参数/policy 边界。round 总耗时 1,309.78 秒，两 turn 合计 47 MCP、2,284,358 tokens。
- 最终 candidate 4 文件、47,904 bytes，digest
  `f7f75cb23e6da345a06818863d13b83bd337b77679692012c8b6ed5cee730b1b`；static validation 和 frozen
  `prepare -> trial -> registered-plan probe -> rollback` 均通过，workflow 到达 `awaiting_review`。所有模型可见性与 filesystem
  boundary audit 为 0 violation；未接受、激活或发布。
- 独立业务审核仍拒绝。候选把所有 response 限为 2 MiB，使声明的 4 MiB media policy 不可达；生产默认 200 fetch 下又没有累计
  encoded-byte/media-unit ceiling，约 12 个接近 2 MiB 的 fetch+store 已会耗尽 64 MiB RPC 并回滚整轮。trial 只选小型静态样本，
  没有覆盖该边界。
- 视觉入口只支持各自一个易处理语义类型，其他已观察且公开可取的变体三次后永久 unresolved；已完成实体若随后出现 type/count 冲突，
  defer 发生在 `media_complete=false` 之前，旧 true/旧媒体仍被宣称完整。listing parser 仍从整个嵌入树选择最大数组而不绑定 collection；
  novel detail 的读者媒体与稳定关系仍缺失；所有 pending 失败原因又都折叠为同一个 `SiteDataError`。

## v19/v89 before r58

- prompt/guide 升为 `site-ai-agent-fresh-v19` / `site-ai-generation-guide-v89`：每轮累计 encoded bytes 或 media-unit 上限必须显式执行，
  per-response cap 不构成证明且 body/media policy 必须一致；可行且有价值的源语义变体不能用“只支持简单子集”规避 collection coverage。
- 新 type/count/version 证据必须在可捕获 defer 前耐久失效旧 completeness；listing carrier/schema 必须绑定请求 collection，不能挑任意最大
  nested array；失败 reason code 必须区分 status/parse/type-count/size，而非统一 wrapper 类；文本主内容不能使读者媒体或稳定 parent/sequence
  关系自动变成冗余。通用 approved topic 与无目标字面量回归同步更新。

## r58-r63c

- r58 从 r57 candidate 以真实 `gpt-5.6-sol/high` 修订：模型 704.67 秒、30 MCP、2,342,450 total tokens（2,069,248
  cached input、248,971 uncached input、24,231 output），round 736.38 秒。rollout visibility gate 将代码中的 ContextVar
  `token` 误报为 credential；host-only 顺序重建得到 6 文件、65,877 bytes、digest
  `2562f3693e756b44aa3781d39772a2aa9ade825068516bf980b528960fa71035`，未执行动态放行。
- r59/r59b 均为无模型回放（8.97/9.19 秒），同一 digest 稳定失败于 listing semantic type 与 collection 不一致；未进入 review。
- r60 `sol/high` 模型 347.66 秒、29 MCP、1,037,577 total tokens（909,568 cached、117,429 uncached、10,580
  output），round 361.06 秒；visibility gate 再次误报。重建得到 7 文件、72,250 bytes、digest
  `ce90f7a43f2a6230381dd973a3395c1d91ba478f82fb6fc6bac22f2a1e904183`。r61 无模型回放 8.97 秒，失败于 malformed stable identity。
- r62 `sol/high` 模型 553.03 秒、20 MCP、926,326 total tokens（830,464 cached、79,967 uncached、15,895 output），
  round 563.59 秒；重建得到 8 文件、76,046 bytes、digest
  `6cbe6bc3e81df6d685a6e0eba32200fc8135e67e30fb1d6dfbf95f95b6afdded`。r63/r63b 无模型 preflight 因
  `non_public_target` 未进入候选；r63c 8.87 秒回放仍报 malformed stable identity。
- 上述 visibility 失败的 host-only provenance 复核未发现 credential、DSN、代理端点、宿主路径或前轮产物；规则随后区分
  ContextVar handle、属性读取与可信 reference/source，同时继续阻断真实敏感值。所有轮次均未 accept、activate 或 publish。

## r64-r69

- r64 使用 prompt v20、`sol/high`，3 个 fresh turn 合计 689.37 秒、54 MCP、1,852,945 tokens（1,666,304 cached、
  174,573 uncached、12,068 output），round 770.94 秒。依次修复 ad sentinel、`run_recurring(..., started)` 与 archive datetime
  JSON-safe；8 文件、76,613 bytes、digest `baeb22d587a42a2526e4f2d8320663960cbe6a100b6e95398c203c1f2a53dd1d`
  通过 frozen validation 到 `awaiting_review`。r65 无模型 34.39 秒复验同一候选通过，但未业务接受。
- r66 使用 prompt v21、`sol/high`：模型 544.91 秒、11 MCP、564,747 tokens（403,763 cached、136,522 uncached、24,462
  output），round 613.09 秒。10 文件、92,772 bytes、digest
  `a3f37206835cad8e9813c37e2de96dd2dd4143d7022fd9368dd01d8da3fd5115` 到达 review；加入预算/调度、完整 URL/collection parser
  绑定、novel relation/cover 与三入口 trial。
- r67 `sol/high` 模型 657.25 秒、44 MCP、1,903,909 tokens（1,407,641 cached、471,883 uncached、24,385 output），
  round 695.48 秒；visibility gate 误报后重建 10 文件、97,586 bytes、digest
  `1d2d47c693b9c242b5f3815b1e6b0ac3699ae6994edec01400a45ec3ba666b7a`。r68 无模型 33.34 秒复验通过到 review。
- r69 使用 prompt v24/guide v94、`sol/high`：模型 476.88 秒、21 MCP、1,211,527 tokens（1,072,640 cached、128,205
  uncached、10,682 output），round 538.04 秒；10 文件、99,398 bytes、digest
  `6130d30e1245ceac01a7216a35722ea4b989ab21cb782da7c8042d1f0141b082` 到达 review。修复 sentinel、低预算调度、retry continuity
  和 archive status/MIME/host 检查；仍未接受、激活或发布。

## r70-r72

- r70 使用 prompt v25/guide v95、真实 `sol/xhigh`：模型 1,732.74 秒、58 MCP、6,792,459 tokens（6,006,016 cached、
  727,542 uncached、58,901 output），round 1,805.24 秒；10 文件、106,426 bytes、digest
  `1100019e9848bcc3979d93e3c7c011d6e82768432efabd8d8b80e76089d1d5d7` 通过 frozen validation 到 review。
- r70 独立业务审核拒绝：小说 reader media/secondary metadata 与关系保存不完整；malformed type/count/cover 仍可保留或形成错误
  completeness；ugoira ZIP/frames、媒体 work identity 与 registered-router 自身代表性未证明。候选未 accept、activate 或 publish。
- r71 使用 prompt v26/guide v96、`sol/high` 从 r70 replay 修订。宿主连续开启 9 个 fresh authoring run（8 次 finish、最后
  refuse），模型合计 4,074.30 秒、171 MCP、9,937,426 tokens（8,671,342 cached、1,166,767 uncached、99,317 output），
  round 4,396.66 秒。动态反馈依次包含 RPC ceiling、blocked URL、HTTP timeout、ugoira incomplete、重复 timeout 和 blocked URL；
  最终无 review candidate。全部 model-visible、rollout、draft 与 filesystem audit 为 0 violation。
- replay reconstruction 原先遗漏 `patch_draft_files`，现按成功响应、输入 CAS、replacement 顺序/唯一性、最终 byte count 和 SHA-256
  重放 write/patch/delete。r72 无模型 56.30 秒精确重建 r71 的 8 个成功 delta：9 文件、109,081 bytes、digest
  `2beee82d2e00d16394e4b0c147e6a4543dc60bb8579fccd5d571c78452b90de6`，visibility 0；frozen validation 失败于
  `RuntimeError: timeout: HTTP helper timed out`，未进入 review。
- r72 独立审核仍拒绝：`imageResponseOutData` 未处理，secondary novel metadata/cover malformed 时可丢正文或误 complete；malformed
  type/count 不能可靠失效旧 completeness；ugoira 未验证 ZIP 可读性和精确 frame entries/order；媒体 URL 只绑定 host 未绑定 work；
  registered-router trial 汇总仍依赖此前直接调用；ugoira MIME 与 series 语义未闭合。已确认 archive 先绑定 durable incomplete、零字节
  artifact 被拒绝、普通大图采用 host capture、series missing/null 已区分。

## Host-loop controls and r73

- workflow 对同一脱敏 validation fingerprint 只允许一次模型修订；第二次保持 sealed digest 与 `validating` 状态、释放 claim 并
  `stop_without_model`。HTTP helper `timeout/network_error/http_failed` 归为 infrastructure retry，blocked URL、response-too-large 与
  候选自身 byte/time ceiling 仍归 authored revision。adapter 只保留最后一次 static+visibility audited immutable tree。
- benchmark 增加一次同 digest 的 host validation retry、最后 audited candidate fallback，以及跨 fresh revision 的累计 wall/tool/total-token/
  uncached-token 预算。预算按每个 generation 最后一个 session-cumulative stream snapshot 计费，异常指标缺失时 fail closed，并在每次调用后
  恢复 Codex 环境变量；尚未启动新的真实模型轮次。
- r73 从 r72 digest 做无模型回放，106.59 秒。两次相同 timeout 后 `host_validation_retries=1`，job 保持 `validating` 和原 digest，
  没有模型调用。新增 host-only trace 将根因定位到 `registered_plan_probe` 的第一个 `http.get`：宿主只给
  `max_fetches=1,max_seconds=5`，候选公平预算预留清理时间后把实际 helper timeout 压到 1 秒。trace 不进入 validation feedback。
- r74 在执行边界 preflight 阶段 4.38 秒退出，原因是 package child control handshake 的一次基础设施超时；未进入 replay、未调用
  模型、未修改候选。该次与业务 validation timeout 分开归类，未用于质量比较。
- 修复宿主 registered-plan probe 的通用预算为 `max_fetches=1,max_seconds=15`，保留单 fetch 上限但不给候选唯一请求压成 1 秒；同时
  trace 改为固定字段/类型、最多 64 行、已知 route/MIME 白名单、每 invocation 随机 HMAC target identity，并按 dispatch 开始时的
  phase 绑定网络证据，避免后台请求污染相邻 hook。
- r75 从同一 r72 digest 做无模型回放，46.07 秒，visibility audit 0，frozen
  `prepare -> trial -> registered-plan probe -> rollback` 通过并到达 `awaiting_review`；没有模型、accept、activate 或 publish。
  这只证明宿主 probe timeout 根因已消除，不改变 r72 的独立业务审核拒绝结论。

## r76 and round closeout

- r76 按约定使用真实 `gpt-5.6-luna/max`，从 r72 的 9 文件、109,081 bytes 候选
  `2beee82d2e00d16394e4b0c147e6a4543dc60bb8579fccd5d571c78452b90de6` 开始。preflight 的 CLI、MCP、迁移、数据数据库、
  隔离权限、代理池和网络探测均 ready；模型只看到 `pool:auto` 与 opaque route ID，没有看到代理端点或端口。无模型 replay 的
  frozen validation 通过并到达 `awaiting_review`，随后只执行一次 review CAS 和一次真实 revision model call。
- 模型只调用 5 次 MCP：一次 `list_draft_files`，四次 `read_draft_files`，读取 `router.py`、`lifecycle.py`、`runtime.py` 和完整
  `pixiv.py`。没有 draft write/patch/delete、live fetch、guide/knowledge/notes/reference、`validate_candidate` 或 finish。已有实质读取后
  连续 300 秒没有新进展，provider stall；模型耗时 572.317 秒，round ledger wall 632.800 秒，79,956 total tokens、28,500
  uncached tokens。round 的 2,400 秒、160 tools、12,000,000 total tokens、1,000,000 uncached tokens 均未耗尽，因此该轮记为
  `inconclusive`，不作为候选质量样本。
- revision 没有产生新候选。`replay-candidate`、`candidate-before-review` 和失败 fallback `candidate` 逐文件一致，仍为上述 digest；
  没有 `candidate-after-review`，也未 accept、activate 或 publish。r72 的独立业务拒绝结论保持不变。
- 本轮收紧了宿主边界：`_RoundBudgetGenerator` 累计整个 round 的 wall/tool/total-token/uncached-token 使用量，成功调用缺失指标时
  fail closed，异常上的畸形 metrics 不再遮蔽原 provider 异常，并在每次调用后恢复 Codex 环境变量。invocation trace 只允许固定字段、
  类型和 64 行上限；恶意或异常 `Mapping` 只会丢弃该行，不会掩盖原验证错误。
- r76 后的只读收尾审计又发现并当轮关闭两个残余边界，未再调用模型。trace 现在只接受精确内建 list/tuple/dict/scalar，限制行、键和
  异常图节点，任何 hostile slice/getter/`BaseException` 关系读取均不会执行或遮蔽原失败；benchmark 的 failure diagnostics 同步使用有界、
  逐属性保护的异常遍历。round ledger 只接受正确 profile、observer 已连接的最后完整 stream snapshot，兼容真实 provider 的顶层
  `stream_budget`、aggregate `turns` 和 `attempts` 形状；partial/stale/aggregate-only、bool/负数/超大计数和错误 profile 全部闭锁，
  并立即规范化复制 elapsed 与三个计数器，避免嵌套 diagnostics 的 TOCTOU。round 创建前的旧 history 由 offset 隔离，不污染本轮。
- 通用 review instruction 压到 2,495 字符，并将 `replay-proven` 改为不泄漏来源的 `current reviewed candidate`。它补齐了这些通用
  release gates：辅助元数据失败不得丢主内容；absent/null/malformed 三态；畸形 identity/type/count/carrier 先失效旧 completeness；
  media 必须绑定实体和 semantic variant；容器需证明可读性与精确有序成员；registered scheduler route 必须从受控前态证明自身结果；
  ordered relation 必须验证 ordinal/direction/member consistency。未加入当前站点专用提取提示。
- prompt、model-visible tree 和 filesystem boundary 审计均为 0 violation；未发现代理坐标、数据库连接串、凭据、宿主路径、历史轮次、
  前轮 digest 或评测文档泄漏。approved knowledge 仍只有通用笔记，模型也没有写 notes，未引入 candidate 或站点噪音。
- 收尾验证：`test_site_ai_real_generation_benchmark.py`、`test_site_ai_validation.py`、`test_site_ai_helper_rpc.py`、
  `test_site_ai_workflow_runner.py` 共 146 项聚焦测试全部通过；lifecycle executor、`agent_prompts.py`、benchmark 与新增回归通过
  `py_compile`，`git diff --check` 通过；review instruction 长度仍为 2,495，通用性回归通过。按本轮结束指令，到此停止，不再启动
  后续真实模型轮次或 luna/terra/sol 矩阵比较。
