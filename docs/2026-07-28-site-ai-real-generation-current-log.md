# Site-AI 真实生成现行实验日志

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
