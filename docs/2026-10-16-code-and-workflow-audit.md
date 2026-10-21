# 代码与流程冗余审计

原始审计基线为 2026-10-16 工作树，包含尚未提交的第六轮精简。审计按现行需求和实际调用链识别无消费者代码、
无效自证与重复计算，不把“已有测试”或“历史报告说已完成”视为功能必须保留的理由。

用户随后授权实施全部 18 项，现已完成对应代码调整；下表记录结果，后文保留实施前证据与当时的建议。
二进制 diff 已按用户决定改为变更摘要；真实网络抓取耗时及统一归档接口也已实施，单独登记，不计入这 18 项。
提交前 `--validate` 的独立短命资源、提交后 exact-commit validation、activation prepare 均保留。

## 项目目的与实际结构

平台有三条产品主线：通过 package 显式保存网页并离线回放；持续扫描 URL 并结合 Learning 调整主题 frontier；
让 LLM 生成站点 package，经 exact commit 验证、人工审核后激活。package 是可信应用代码，平台承担资源、持久事实、运行监督与结算。

| 目录或入口 | 实际职责 | 精简时应守住的边界 |
| --- | --- | --- |
| `src/aichiver/app.py`、`api/`、`cli/` | 单服务资源组装、HTTP、在线 CLI | 在线入口共享 AppResources；CLI 不再启动第二个 coordinator |
| `packages/`、`authoring/` | 每 package FIFO Cell、RPC、Git source、生成、审核和发布 | 当前源码由数据库 commit 决定；取消、drain、提交结果确认有独立意义 |
| `archive/`、`capture/`、`db/`、`infra/` | URL/Artifact/Capture、HTTP/browser、事务、持久文件 | graph 与 bytes 完整性、真实锁和唯一约束继续保护数据 |
| `crawl/`、`learning/` | 单队列扫描、快速反馈、periodic、模型与人工标注 | package 提交与后续结算分开，允许至少一次执行；模型代际和证据 CAS 保留 |
| `src/site_package_sdk/` | 站点接口、默认 hooks、Template Tree | 公共能力不能仅因生产调用较少而删除；内部不可达分支可以删除 |
| `frontend/` | 运维和审核界面 | 当前 revision、审核 epoch 与完整性失败要准确展示 |
| `benchmarks/g2/`、`local_experiments/` | 独立评估、sealed 证据和真实模型实验 | 不属于生产 wheel，但真实评估要求不是冗余 |

静态规模：`src/aichiver` 为 253 个 Python 文件、30,862 行；SDK 为 51 个文件、12,463 行。
这是本轮二进制 diff 修改前的文件行数，不代表每行都应缩减。优先删除没有消费者的机制，再减少真实路径中的重复工作。

## 18 项实施结果

| 编号 | 已实施的精简 | 保留的行为或边界 |
| --- | --- | --- |
| 1 | 域名归档先取轻量 Capture ID，合并排序、截页后才批量读取并验证展示项 | GET/POST 顺序、游标、has_more 与展示项完整性失败 |
| 2 | 删除 `claim_owner`、`claim_expires_at`、`frontend_static_root` ORM 列及无效写入；activation intent 只传所需 frontend 名称 | `claim_epoch`、frontend 路由名称；schema 变更使用 fresh 建库，不加旧结构兼容 |
| 3 | `ensemble.update()` 与 family 更新返回 `None`，删除无人消费的完整预测 | 梯度所需成员预测、非法输入检查、成员更新原子性与 checkpoint |
| 4 | 有 observer 的进程输出逐行消费，不再驻留完整 stdout/events；adapter 增量汇总指标 | `events.jsonl`、消息/工具去重、checkpoint、取消、超时、尾行及进程树清理 |
| 5 | evaluation 删除紧邻 open 的重复 sealed 验证 | open 在消费证据前完整验证；较早 load 与稍后 open 的独立边界仍保留 |
| 6 | 文件正文改为 stat/seek/有界读取；不可变 revision 的文件列表、类型与 diff 用有上限的 LRU 复用 | UTF-8/base64 分页、revision 身份；冷缓存与 Package 0 限制见下文 |
| 7 | Frontend 先解析路径、MIME 和 stat，再处理 HEAD/ETag；普通 GET 才读正文 | current、410、缺失资源、SPA fallback、Package 0 no-store |
| 8 | 删除 JOIN 已保证的 response/request file ID 投影及 Python 等式复查 | 缺失 Artifact/packfile、非法 locator、offset 与 written_bytes 检查 |
| 9 | POST identity 的锁并入 lookup 及唯一冲突后的重读，删除 writer 第二次查询 | 同 identity 归档串行化、不同 request body 分离 |
| 10 | Replay 决策删除无消费者字段、预解码和 HTML 猜测后备 | MIME parser、HTML/CSS/JS 改写及 multipart/boundary 原样输出 |
| 11 | 统一 canonical origin 规则，由 Settings 规范化配置；链接改写复用该结果 | 外部目标 URL 规范化、请求 Origin 校验与 origin 隔离 |
| 12 | Template Tree 删除恒为 False 的替代候选开关、不可达包装与 `multiple_templates` 分支 | 真实 envelope/hybrid 路径及 lossless/round-trip certification |
| 13 | 删除无消费者的 shared-markup helper 子树及失效导出/import | `markup_profile()` 和实际使用的 shared-markup refinement |
| 14 | Hole profile 编译一次 Plan，并复用 `plan.template` | malformed codec、partial extraction 与 origin 语义 |
| 15 | 删除 G2 无入口的 policy 文件读取、`verify_sealed_evaluation()`、`_valid_weak_correction()` | 实际 workflow 的 decode/open 验证和 Gate |
| 16 | 删除空 adapter `close()` 及包装；`recovery.json` 改为空 `recovery` marker | 活动 session 取消/等待和恢复标记的存在判断 |
| 17 | 删除精确 schema 总数快照、无用 import-graph helper 和自制 fixture 依赖图 | 明确类型/约束/sequence 规则、fresh 建库、fixture 位置与 marker 规则 |
| 18 | Codex 同一 attempt 复用 rollout 路径，从文件末尾查找最后完整 token counter | before/after 差值、session 切换、中断尾行及 partial/unavailable 指标 |

源码分页的优化减少了重复工作，不代表每次请求都只做一页大小的工作。首次文本/二进制分类仍可能扫描整个文件，
diff 冷缓存仍会遍历两棵树、读取完整文件并生成完整差异。LRU 以文件系统路径和 Git OID 为键，文件列表、类型和 diff
分别最多保留 32、256、8 项；这是条目上限，不是总字节上限，并发冷缓存也不保证只计算一次。
Package 0 没有不可变 Git OID，绕过文件列表和类型缓存，不把固定的 `deployment` 当作内容身份。

## 原始审计证据：优先处理的七项

以下 18 项描述的是实施前状态，符号与行号对应原始审计基线；实施状态以上表为准。

### 1 域名归档页仍在验证不会展示的 Capture

证据：[domain service](../src/aichiver/application/domains/service.py) 第 113、129 行，
[capture selection](../src/aichiver/archive/replay/capture_lookup/selection.py) 第 102、131 行。

`domain_capture_page()` 分别获取 GET 和 POST 的 `limit + 1` 个完整 graph，并立即验证全部候选；随后才合并、排序和截页。
页面展示 50 条时最多验证 102 条。未展示的损坏候选会导致当前页失败。这违反已确认的“只验证实际展示条目”，
属于第六轮遗漏的入口，不需要重新做产品取舍。

无数据库探针在 `limit=1` 时观察到新、旧两个 Capture 都被验证，第二个旧 Capture 的模拟损坏使整个页面失败。
现有相关 6 项单测全部通过，因为 service 测试替换了整个 `domain_capture_selections()`，没有覆盖真实组合。

建议先查询轻量 ID 候选，合并截页后复用现有批量 graph 验证。保留 GET/POST 同秒顺序、cursor、has_more 和展示项损坏失败。
顺便删除第 181 行对已解码 Capture 时间的再次解码。回归重点是落选/lookahead 损坏不影响当前页，翻页真正展示时仍失败。

### 2 三个持久字段已经没有生产消费者

证据：[LlmJob](../src/aichiver/db/models/console.py) 第 32、62 行，
[SiteAiPackage](../src/aichiver/db/models/site_ai.py) 第 150 行，
[activation](../src/aichiver/packages/environment.py) 第 261 行。

- `claim_owner`、`claim_expires_at` 只剩 ORM 定义和 schema 快照测试，没有生产读写。第四轮文档写成已删除，代码仍保留。
- `frontend_static_root` 在 activation 时写入，生产没有读取。源目录由 Git 中的 `frontend.json` 定义，发布后请求读取物化文件。

建议删除这三个列、无效写入和对应快照断言，按现有规则重建 fresh 数据库，不写兼容迁移。
`claim_epoch` 仍用于审核并发身份和工作区隔离；`frontend_registered_name` 仍用于路由，均应保留。
验证 fresh 建库、审核旧 epoch 拒绝、frontend 发布与 current 请求即可。

### 3 模型更新仍计算无人使用的完整预测

证据：[ensemble](../src/aichiver/learning/model/ensemble.py) 第 130 行，
[FTRL](../src/aichiver/learning/model/ftrl.py) 第 135 行，
[family](../src/aichiver/learning/model/families.py) 第 145 行。

`ensemble.update()` 先为所有成员计算完整预测，包括 confidence、feature support、disagreement；
随后计算梯度时又逐成员计算预测。结果经 `family.update()` 返回，但生产 runtime 的三个调用点和 G2 replay 的四个调用点全部忽略返回值。
校准消费的是调用者保存的 `served_prediction`，不需要这份临时完整预测。

小型计数探针确认：默认 3 成员的一次更新计算 margin 6 次、confidence 3 次。
建议训练方法返回 `None`，保留梯度所需的一次成员预测，删除更新阶段额外的完整预测和只为 confidence 服务的分组。
相同训练序列必须得到相同 z/n、observation count、calibration 和 checkpoint；零权重、不合法权重和成员更新原子性保持。
第六轮删除的是更上层的两次预测，没有覆盖这里。

### 4 Authoring 输出同时完整保存在内存和审计文件中

证据：[process tree](../src/aichiver/infra/process/tree.py) 第 86、94、144 行，
[CLI adapter](../src/aichiver/authoring/adapters/cli.py) 第 35、49、97 行，
[authoring service](../src/aichiver/authoring/service.py) 第 131 行。

进程层把所有 stdout 行放入列表，退出后 join 成完整字符串；adapter 同时保留全部已解析事件；service 又把事件写入 `events.jsonl`。
成功路径完全不消费 `proc.stdout`。单条 65,536 字符 payload 的小探针确认原始输出与解析对象同时保留。
没有 token 上限时，这种保留方式随整个回合输出增长。

建议以逐行事件消费为唯一处理入口，增量累计 usage/tool 计数、session 和最后 terminal，审计继续落盘。
Claude 消息与工具去重 ID 仍需保留，因此不能宣称该处理变成严格常量内存。
删除成功路径的完整 stdout 重建和全量 events 驻留。取消/超时通常仍能排空并交给 observer；
observer 自己失败后未处理的尾段，以及不完整末行，需要继续正确结算指标。
这项优化不增加输出上限，也不取消审计、checkpoint、墙钟超时或进程树清理。

### 5 G2 sealed evaluation 连续验证同一份完整输出

证据：[rollout](../benchmarks/g2/learning_frontier/rollout.py) 第 290、300 行，
[sealed](../benchmarks/g2/learning_frontier/sealed.py) 第 367、409 行。

`evaluate_sealed_rollout()` 先调用 `verify_sealed_run_output()`，随后 `open_sealed_evaluation()` 第一行再次调用它。
CLI 更早的 load 阶段也验证过。验证会重读 output、私有 snapshot 和 receipt，并重新构造 base64 JSON envelope；
输出上限为 800 MiB，因此重复的是完整数据处理。

建议先合并 evaluation 内的两次验证，把 open 放到证据消费前，保留一次完整边界检查。
load 与稍后 open 之间可能存在时间间隔，不应直接假定早先检查永久有效；进一步合并需要复用本次读取的明确快照。
保留 output/snapshot、claim/receipt、registry/config/policy 绑定和篡改测试，不改变 Gate。

### 6 源码分页只限制响应大小没有限制实际工作量

证据：[console payloads](../src/aichiver/packages/console/payloads.py) 第 84、104、118、183 行。

文件每翻一页都会 `read_bytes()` 整个文件，并完整 UTF-8 解码来判断类型。diff 每翻一页都会遍历两棵文件树、
读取全部文件并重新生成完整差异。文件列表也每页重新遍历排序整棵树。
探针读取两个各 8 字节的文件页，实际完整读取 128 字节文件两次；两个 diff 页完整生成差异两次。

建议文件内容采用 stat/seek/有界读取，文本编码判断按当前不可变 revision 复用；diff 按 base/candidate Git OID 对生成一次并复用，
或者改成按文件查看差异。两种方式需要比较实现复杂度，不能用另一个 fingerprint/manifest 系统替代当前问题。
Package 0 使用 `deployment`，不适合直接套用永久 OID 缓存。
应验证 UTF-8 边界、二进制、空文件、模式变更和相同 OID 多页一致性。

### 7 Frontend 的 HEAD 与 304 仍完整读取资源正文

证据：[frontend route](../src/aichiver/api/frontend.py) 第 145、164、171 行，
[release storage](../src/aichiver/packages/frontend/storage.py) 第 49 行。

路由先 `read_asset()`，然后才检查 If-None-Match 或 HEAD。65,536 字节文件的探针中，
HEAD 200 与条件 GET 304 都返回空正文，却各读取完整 65,536 字节。

建议先解析 current revision、实际资源路径和 stat，判断 ETag/HEAD 后再为普通 GET 读取正文。
ETag 已由 revision/path 得出，不需要读内容才能计算。保留 current 检查、410、缺失文件错误、SPA fallback 和 Package 0 的 no-store。
用普通小文件验证 HEAD/304 没有正文读取，不需要压力测试。

## 原始审计证据：可以继续精简的十一项

### 8 Graph 验证重复检查 JOIN 已保证的文件 ID 等式

证据：[artifact graph](../src/aichiver/archive/persistence/graph.py) 第 33、37、75、96、162 行。

SQL 已按 `ArtifactFile.id == (Artifact.id >> 40)` 连接 packfile，却再投影 `response_file_id/request_file_id`，
传入 Python 重做同一等式。正式 `CaptureGraph` 来自这一查询，没有另一个生产构造入口。
可删除两个字段、投影、参数和等式检查；保留缺失 Artifact/packfile、locator 范围、offset 与 written_bytes 完整性检查。
专门手工拼接违反 JOIN 条件对象的单测可删除，真实缺失、截断和非法 locator 测试保留。

### 9 POST identity 查询和加锁重复一次数据库往返

证据：[CaptureWriter](../src/aichiver/archive/writer.py) 第 76 行，
[URL persistence](../src/aichiver/db/url_persistence.py) 第 451 行。

writer 先 `get_or_create_post_url()` 查询，随即按返回 ID 再 `SELECT FOR UPDATE`，并检查刚返回的行是否消失。
这个 helper 唯一生产消费者就是 writer，可以把锁并入 lookup，包括唯一冲突后的重读；新插入行由本事务持有写锁。
删除第二次查询和附带防御分支，保留条件归档所需串行化。验证同 identity 并发归档与不同 request body 分离。

### 10 Replay 决策中的无用字段和 HTML 猜测后备

证据：[rewrite decision](../src/aichiver/archive/replay/rewriter/decision.py) 第 11、49、65 行，
[replay route](../src/aichiver/api/replay.py) 第 126 行。

`should_rewrite`、`reason` 只有测试读取，生产只用 `mode` 和 `boundary_framed`。
每次 replay 先解码前 4096 字节，只为缺失 Content-Type 时猜测 HTML；官方 writer 已把缺失类型规范为 octet-stream，
graph 又拒绝空值，正常数据不需要这个后备。
可删两字段、预解码、`decoded_text` 参数和 `_looks_html_like()`。

畸形非空 MIME 仍可能经直接 SQL 写入；应让现有 Content-Type parser 报错，不能继续把 parser 的 ValueError 吞掉再猜 HTML。
保留 multipart/boundary 原样输出及正常 HTML/CSS/JS 改写。

### 11 固定 origin 在每条链接上重复规范化

证据：[rewrite runtime](../src/aichiver/archive/replay/rewriter/runtime.py) 第 31 行，
[URL identity](../src/aichiver/url_identity.py) 第 117、176 行。

Settings 已处理配置 origin，但每个 HTML/CSS/JS 链接再次进入 `_validated_origin()`，其中还重复调用 URL 规范化。
3 链接的小型探针触发了 3 次固定 origin 验证。归档历史每条 replay URL 也重复处理。
建议在 Settings 或本次重写入口完整规范化一次，内部复用 origin/路由前缀。

当前两套 origin validator 的 IDNA/percent 规则不完全一致，必须先统一语义再删循环内验证。
每个外部目标 URL 的处理、请求 Origin 校验及 origin 隔离继续保留。

### 12 Template Tree 的保守替代候选开关恒为 False

证据：[induce API](../src/site_package_sdk/template_tree/induce/api.py) 第 85、163、273、341 行。

所有入口都传 `include_alternatives=False`，递归只转传，`_with_conservative_candidate()` 后半段永远不执行。
可删开关、阈值和包装函数，成功路径直接返回候选；唯一调用必传的 certified 参数也可以去掉 None 后备。
现有 monkeypatch 阈值的测试并未触达该死分支。

[tool](../src/site_package_sdk/template_tree/tool.py) 第 52 行的 `multiple_templates` 分支也只在测试伪造内部返回值时触发；
真实 induce 只返回零个或一个结果，可一并移除这类自证。真实 envelope/hybrid 分支和 lossless/round-trip certification 必须保留。

### 13 Shared markup 审计工具存在无消费者子树

证据：[markup audit](../src/site_package_sdk/template_tree/markup_audit.py) 第 160 至 242 行。

`row_markup_profile`、`shared_markup_candidate`、`shared_markup_candidates`、`shared_markup_candidate_page`
只有文件内部互调和导出声明，全仓源码、脚本、实验、文档和测试没有消费者。
这约 83 行包含内部字典形状防御、后备、投影和分页，可连同失效导出/import 删除。
保留真实调用的 `markup_profile()` 以及 shared-markup refinement。这里删除未使用辅助 API，不删除 Template Tree 能力。

### 14 Hole profile 对同一 codec 解析两遍

证据：[Template Tree tool](../src/site_package_sdk/template_tree/tool.py) 第 147、148、549 行。

`profile_codec_holes()` 先经 `_sample_field_values()` 编译 codec，再调用 `from_codec_html()` 解析同一源码获取 metadata。
冷缓存探针确认解析两次。入口编译一次，向 helper 传 Plan，随后使用 `plan.template` 即可。
保留 malformed codec 入口检查，验证 embedded JSON/non-DOM origin、partial extraction 和 profile 内容一致。

### 15 G2 三条没有入口的验证路径

- [rollout catalog](../benchmarks/g2/learning_frontier/rollout_catalog.py) 第 554、802 行：`load_rollout_policy_json()`
  无调用，唯一 helper `_read_policy()` 的 symlink、O_NOFOLLOW、前后 fstat、分块读取和大小检查随之成为死代码。
  实际 workflow 使用 `decode_rollout_policy_json()` 处理已读取 bytes。
- [sealed](../benchmarks/g2/learning_frontier/sealed.py) 第 438 行：`verify_sealed_evaluation()` 只有定义和导出，没有调用。
  实际 `open_sealed_evaluation()` 的读取验证仍保留。
- [evidence producer](../benchmarks/g2/learning_frontier/evidence_producer.py) 第 1272 行：`_valid_weak_correction()` 无调用。

可以删除整个无消费者路径及专用 imports，减少约 80 行以上。不能由此推导其他仍执行的 sealed 检查都多余。

### 16 空 adapter 生命周期与只作为 marker 的 JSON

证据：[Codex adapter](../src/aichiver/authoring/adapters/codex_cli.py) 第 116 行，
[Claude adapter](../src/aichiver/authoring/adapters/claude_cli.py) 第 76 行，
[LLM protocol](../src/aichiver/authoring/llm.py) 第 81 行，
[workspaces](../src/aichiver/packages/source/workspaces.py) 第 62 行。

两个 adapter 的 `close()` 都为空，CLI 子进程已经在每 turn 收尾；可删接口与仅为调用它建立的生命周期包装。
真正关闭活动 session、取消运行、保存 checkpoint 的方法仍要保留。

`recovery.json` 写入 claim_epoch/reason，但唯一正式读取只是 `.is_file()`；内容没有恢复消费者。
可以收缩成明确 marker，删序列化和无用参数。marker 本身是否也能删，需要先证明所有失败恢复状态都由数据库/checkpoint 等价表达，
不能把“内容无用”直接等同于“恢复存在标记无用”。

### 17 测试正在维护一些已经失效的结构快照

证据：[schema tests](../tests/unit/db/test_model_schema.py) 第 28、157 行，
[migration tests](../tests/unit/db/test_migration_contract.py) 第 35 行，
[test import graph](../tests/contract/import_graph.py) 第 41、83 行，
[test layout](../tests/contract/test_test_collection_layout.py) 第 35 行。

schema 测试冻结表、FK、UNIQUE、index 的精确总数，重复维护全表名清单，且把已经无消费者的 `claim_expires_at` 列列入正确答案。
本轮运行该文件 8 项全部通过，说明“通过”只表示结构与快照相同，不能证明保留字段有需求。
建议删除纯数量快照和重复清单，保留明确业务不变量、数据类型、真实约束行为与 fresh 建库测试。

`strongly_connected_components()`、`transitive_imports()` 已没有任何调用，可以直接删除。
测试布局中自制 fixture 依赖图只为判断 integration 文件内是否混入不同类型测试，属于组织规则检查；
可收缩为 pytest marker/fixture 位置规则。Runtime 构造数量、禁用词字符串扫描只能作弱提示，不能替代共享资源的行为验证。
SDK import、文档链接和生产可达性检查仍有独立用途，不建议整包删除 contract tests。

### 18 Codex 指标每轮两次从头解析会话历史

证据：[Codex adapter](../src/aichiver/authoring/adapters/codex_cli.py) 第 86、90、220 行。

续接前后各调用一次 `_rollout_usage()`；函数只需要最后累计 token_count，却每次 glob session 文件并逐行 JSON 解码全部历史。
包含 100 条普通消息和 1 条 usage 的合成文件，before/after 两次读取共解析 202 条 JSON，只消费两个累计计数。

建议从文件末尾寻找最后完整 token_count，同一 attempt 复用已找到的路径，session 改变时重新定位。
保留前后差值，否则续接会把历史 usage 再次累计；不需要新持久索引或摘要。
验证中断、损坏尾行、无 usage、多匹配文件及 session 切换，指标仍标明 partial/unavailable。

## 本次已确认的产品取舍

### 二进制 diff 使用摘要

用户确认显示“文件已修改、旧/新大小”。已修改 [console payloads](../src/aichiver/packages/console/payloads.py)：
二进制新增、修改、删除均显示路径、变更类型及旧/新字节数，不再把两份文件完整转成 base64 嵌入 diff。
当时单测同步覆盖三种变化，console payload/service 合计 21 项通过；这属于审计阶段的定向结果。

本次没有扩展成图片预览或下载功能。源码单文件查看的 base64 展示、以及 Accept 要求完整加载 diff 的规则仍在；
是否继续收缩这两项，应作为独立界面取舍。

### 真实抓取耗时与统一归档接口：已实施

脚本使用 `archive.capture(fetch, *, if_changed=False)`。抓取函数在 package Cell 本地执行；返回的
`FetchedResponse` 通过唯一 `archive.store` 宿主端点交给 CaptureWriter，完成规范化、ID 分配、Artifact 和 Capture 插入。
删除公开的旧 `store_response`、`store_response_if_changed` 及宿主 HTTP capture 包装，不保留兼容入口。
`if_changed=True` 仍比较同一 request identity 的规范化内容和 metadata，未变化时复用原 Capture 及其原时间。

用户明确选择只记录网络传输／浏览器导航时间。HTTP 在首次配额放行后、实际发送前开始计时，跨重定向直到完整读完正文；
browser 从 `page.goto()` 前开始，到 `page.content()` 取得快照后结束。初始化、配额等待、后续解析和入库均不计入。
响应携带完成墙钟时间与单调时钟耗时，`with_content()` 保留这两项事实。纯合成响应使用构造时刻及零网络耗时；
第三方抓取库需要自行提供对应测量值，不把整个 callback 耗时冒充网络耗时。

默认 hooks 仍保持抓取、后处理、解析、Learning、发现和归档的独立步骤；归档 hook 复用同一宿主写入，仍可移除。
manual `capture_url` 改用统一 SDK 接口。动态 authoring SDK 帮助按公开导出枚举，正确展示本地 `archive.capture`，
不向生成脚本展示私有宿主 `archive.store`。

Capture ID 使用实际获取完成时刻及实测耗时，不再使用入库时刻和固定零值；duration 编码在单一边界检查位宽，防止溢入 slot。
完成时刻保留整秒精度，耗时为 10 ms ticks，同秒主键碰撞仍可能递增低位，因此历史界面的 started_at 是近似值。

## 仍需比较后才能决定的范围

前端 [pages.ts](../frontend/src/features/site_ai/pages.ts) 维护了文件列表去重、整数检查、字节重编码、base64 合法性、
分页连续性和 revision 对齐。重复编码每个已加载页面可能可以收缩；但 commit 身份、页缺口和完整加载判断直接关联审核展示，
不能笼统删掉 251 行。建议先明确审核体验，再决定哪些验证留在响应入口、哪些分页字段可以由单一值推导。

提交前 `--validate` 统一到 serve 仍属于架构比较：需评估模型回合中的请求桥接、FIFO/锁、取消、环境差异及独立资源生命周期。
本次没有把它列为直接删除项。Learning、默认 hooks、Template Tree、人工审核、fast feedback、periodic 和可选 frontend 都有现行需求，
不能因为尚未上线、当前 disabled 或实现较复杂就判定多余。

## 原始实施顺序与保留边界

下列五步均已实施；界面完整加载规则和候选宿主统一仍需单独取舍。

1. 修复域名列表的验证顺序；这是当前合同下可复现的错误。
2. 删除孤儿字段、无消费者 helper、死分支、空 close 与纯结构快照；数据库按 fresh 规则重建。
3. 消除模型、sealed、codec、origin 的重复工作；以结果一致和调用次数验证，避免构造新的通用验证框架。
4. 调整输出流和源码/静态文件读取；覆盖正常、截断、取消、HEAD/304 和分页边界。
5. 单独补齐真实耗时；界面完整加载规则和候选宿主统一分别讨论，不混进机械清理。

必须保留真实 PK/UNIQUE/FK、URL digest 碰撞复核、graph/正文完整性、模型代际及 Capture CAS、COMMIT 不确定结果确认、
取消和资源清理。平台表保护继续由 ORM metadata 与迁移表自动注入 prompt，不引入运行时 schema 巡检或 SQL 权限拦截。

## 验证记录

原始审计阶段运行了 console 21 项、schema 8 项及域名相关 6 项单测；定向探针覆盖候选验证顺序、模型计算次数、重复解析、
origin 验证、stdout 保留、源码分页和 HEAD/304 读取。该阶段没有执行数据库重建、真实模型调用或极限压测。
新增报告及现行文档的 4 项路径检查通过，`git diff --check` 通过。
这些历史结果仅支撑审计发现，不与实施后的回归数字累加。

实施后的验证：

- `tests/unit tests/contract`：2,756 项通过，包含完整 G2 回归；运行期间生产源码冻结。
- 隔离 PostgreSQL 集成：首轮 394 通过、3 处旧测试失败；修正二进制 diff 旧断言、旧 writer 时钟 mock 和缺少锁方法的查询 wrapper 后，相关 69 项全部重跑通过，覆盖全部 397 项用例。
- 前端：66 项通过，TypeScript/Vite 生产构建通过。
- 最终 `git diff --check` 通过；未执行真实付费模型调用或极限负载压测。

集成测试每项创建并清理独立 fresh 数据库，已覆盖新 schema 的建库、约束及业务使用。
应用库重建已完成：用户确认停止 Pixiv 实验后，核实旧进程已退出且 `webarchiver` 无其他连接，执行
`make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true`，重建为 `0001_fresh_schema`。
复核三个已删除列不存在，GET/POST Capture 和 LLM job 均为零，仅保留 active Package 0；
schema、Artifact bootstrap、默认 package 的 readiness 检查全部通过。服务保持停止，未重启实验。
上述回归不等于真实模型质量、Learning Gate 或容量验收。
