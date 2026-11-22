# 2026-10-31 前端、流程与架构优化：决定与实施记录

实施日期：2026-11-03。延续会话 `18759a2f-6a4e-46c6-a506-b2a05e0747ed` 的两轮审计，不另开一次全量审计。

**当前状态：本轮已按既定取舍完成实施，完整自动化门禁通过。** 200 条发现均保留明确去向；处置、定向证据、完整门禁与未验证边界分别记录，不把分包报告或历史测试当成当前通过证据，也不声称每条原始 verifier 都有独立动态证明。

## 依据、基线与范围

原审计目录为 `/root/aichiver-audit-20261031/`：

- `decisions.md` 保存 Q1–Q8、默认 1–58 的最终取舍；优先于原始方案。
- `findings/<id>.json` 保存 200 条发现的修订 proposal、verifier 与 preserve。
- `manifest.json` 为逐条执行台账；`reports/Wxx.json` 为实施与交接依据，不自动代表验证完成。
- `execution-20261103/` 保存批准计划、初始工作树状态、本轮日志和测试记录，位于运行状态目录之外。

实施前恢复核对显示，上一会话只完成审计，尚未实施这 200 条。当前大量既有未提交修改属于审计前基线，不能回退或算成本轮成果；恢复时比较的 817 个冻结文件无差异。初始 HEAD 为 `c18d7b2`。

本轮只优化主项目，排除实验代码、冻结实验副本、实验数据与 benchmark 实现。不执行真实 LLM 全流程实验或极限压测，不清空运行数据、不重置应用数据库、不覆盖正在服务的前端 dist，不提交或清理原工作区改动。系统依赖沿用，不新建虚拟环境。

## 最终取舍摘要

### Console 与共享前端

- 顶栏手动 Refresh 和 30 秒 timer 只重读 live facts；统计计数只由对应区块 Recompute 显式重算。
- Review queue/current label 不参与 timer，但保留手动 Refresh、业务动作、409/Retry；terms 和 Learning Status 仍参与 timer。
- Live 时间仅在整次刷新成功且数据确有更新时推进，取消不算成功。路由切换聚焦页面 h1，减少高频播报。
- 保留手写 TS wire 类型、自定义 History API 路由与 TanStack Query，不引入 codegen、路由/表单/表格框架或另一套状态管理。
- 首次失败、缓存刷新失败、追加页失败分别展示；空的缓存结果也不能吞掉刷新错误。commit-pinned 源码为 static，Package 0 deployment 源码仍为 live。
- 独立 package UI 保持静态实现；可选数字空值为 null，异步保存不得覆盖后来路由、表单或草稿。

### Overview、Crawl 与 Archive

- Overview 展示同一 AppResources 的 Runtime/Stop、必要 readiness/db_schema；删除 Site AI Packages 聚合列表和 eligible 派生计数。
- 保留 total URL count 与 failed 提示；package counts 为 ready/waiting/modifying/unavailable。黑名单可展示和解除，不新增拉黑按钮。
- Manual Capture 在 pending/running 时每 2.5 秒轮询，终态停止，删除 Check；失败回执仍展示，不重放不确定 POST。
- Archive history 使用 `capture_kind + url_id`，保留一个 identity 的完整历史与同秒顺序。详情直接使用历史条目，删除独立 Capture Detail 端点、冗余 replay_url/identities 和无用过滤。
- 搜索条件留在本地，不写地址栏。历史保留 started_at 和 ID 编码的近似 duration_seconds。
- 显式 POST Capture 的 HTTP 输入按 UTF-8 bytes 限 1 MiB，超限 413；不改 capture_requests schema，也不把此限制推广到 SDK archive。

### Site AI 与人工审核

- jobs 列表是唯一轮询事实源，选中 detail 非轮询、只补诊断。domains 携带 package writer 状态，不额外查 package detail。
- 允许 diff 尚未全部加载时 Accept；diff、candidate 文件列表、正文或追加页发生任何读取错误，都禁用 Accept。
- 保留 exact candidate commit、review epoch、分页连续性/无进展/越界/重复路径、revision 与 diff base 检查；新页 UTF-8 byte length 只算一次。
- 自动 LLM 审核负责时只显示审核中与 Cancel，人工 review 立即 409；达到重试上限转人工后才开放人工动作。
- capability 合并为 generation；effort 包含 ultra。Claude 继续要求显式 model/effort，command 可以缺省；bootstrap 在写入前校验配置。

### Review 与 Learning

- queue 只返回 URL identity；卡片与 Current Label 共用单条 label/evidence 缓存并预取下一条，删除 correction/history 镜像。
- evidence pending/error 时禁用所有标注动作和快捷键；已加载但不完整时才仅允许 abstain。Blind 不泄漏已有标签，DOM evidence 可见。
- 人工标注携带 observed_capture_id 并保留 CAS；mutation 使用提交时目标。成功立即解锁，队列后台刷新。
- 相同 Capture 的人工标签在锁内阻止晚到或复用的 LLM，记录 human_label_current，不训练、不改投影；新 Capture 可以正常接受 LLM。
- batch 并发第二次请求 409；单项证据变化跳过继续，保留已有提交与 onSettled 刷新。
- 所有人工术语决定都展示，limit 只限制未决定项，active 优先并显示总数；不加搜索。
- 标签投影接受现行公式，不借文档修正重新设计评分。Learning Status 只含 durable policy/checkpoints/sweep；不兼容 lexicon 归档 `.rejected` 并 profile-only 回退。

### 宿主、HTTP 与持久化

- APP 的非 GET/HEAD/OPTIONS、非 `/render/` 请求要求 Origin 等于 APP_ORIGIN；保留 replay/package-render Host 隔离和 render 表单例外。JSON 415 是独立检查。
- 开发代理只改写明确配置的开发 Origin，不信任任意 Host。请求形状 422、业务冲突 409；script/contract 502、timeout 504、Cell/宿主后处理/结算失败 503。
- 保留 action_outcome_indeterminate；不重发不确定写操作，不把结算回执不明当成 rollback。
- 常驻 per-package Cell、writer FIFO-start、只读入口绕过、优先级、取消、发布与事务边界保留。只收口重复结果映射，不把所有执行 lane 合成通用流程引擎。
- background crawl 关闭时仍运行显式 pending Capture retry 与 workflow 两条 lane；manual mode 不开启 frontier/periodic lane。
- 结算失败为 `result.status = settlement_failed`、`call_failure = unsettled`；显式 Capture 只有在最终回执事务提交成功后才保存 `CaptureRequest.state = failed`。它不是新增 GetUrlErrorKind，unsettled 不写 processing facts；遗留 running 重启后转为 indeterminate，不自动重放。
- Capture lookup 合并但保留 graph/URL/Artifact 验证与 selection 模块路径；写入保留非阻塞候选锁、GET/POST 独立锁域与 duration-only 碰撞算法。
- ORM 是 schema 权威。声明收口须保持 DDL 等价；不因修改文档恢复 pack 0 的 O_EXCL、首字节检查或 runtime schema 巡检。

### HTML、IO 与 SDK

- page_text_views 使用现有 selectolax Modest 一次有界遍历，保留三元组、signal/version 与诊断，提升特征版本；不换 Lexbor、不引入跨流程 DOM 缓存。
- replay 采用精确 MIME 与持久化 url_kind；page 默认 render 和原样 RenderResult.media_type 各守其边界，保留 charset/boundary 合同。
- 资源引用不构造页面 semantic/surrounding/DOM evidence；保留 direct cookie 隔离、browser 全 context jar 和 httpx decoder。
- Template Tree 非 deep scope 的 extract=false 在 codec 拒绝；其余删减按修订 finding 实施，不增加通用抽象。
- 保留 G2 两个 Parameters、AdmissionAssessment、persisted_url_identity、既有静态文件响应行为；不改 benchmark、不统一所有 re-export、不更名 contract.py。

## 工作包与逐条去向

198 条有唯一主归属，2 条排除。归包项也可能是保持现状、合并、部分实施或仅文档，不等于必须制造 198 次源码修改。

| 工作包 | 主线 | 条数 |
|---|---|---:|
| W01 | Console 共享前端 | 14 |
| W02 | Site AI 与读模型 | 14 |
| W03 | Review 完整流 | 23 |
| W04 | Crawl / Overview / 显式 Capture | 19 |
| W05 | Archive identity timeline | 9 |
| W06 | API / 应用 / CLI 边界 | 17 |
| W07 | Authoring 生命周期与配置 | 16 |
| W08 | Package Runtime / SDK context | 14 |
| W09 | Learning Runtime | 9 |
| W10 | Crawl 调度、admission、结算 | 22 |
| W11 | Archive / DB / Artifact | 12 |
| W12 | IO / MIME / response identity | 9 |
| W13 | HTML 抽取与特征 | 5 |
| W14 | Template Tree SDK | 15 |

- `gap-6`：用户选择手写 wire，排除 response codegen；类型与业务实现一起维护。
- `be-core-14`：ignored 本地缓存删除没有源码优化价值，不做。

共享文件通过明确 owner 串行交接；跨包实施在台账中关联，而非重复改写。同一 finding 的原始 impact 不当成本轮实测收益。

## 验证结果与边界

### 同一冻结工作树的完整门禁

最终证据为原审计目录的 `execution-20261103/final-gates-03.json`。前端、Python unit/contract、PostgreSQL integration 三个阶段的输入快照一致，各阶段运行前后源码均未变化；全部必需分组执行完成，没有失败、跳过、deselected、xfail、xpass 或 collection error。

| 检查 | 最终结果 | 证据目录或日志 |
|---|---:|---|
| Python contract | 331 passed | `final-python-unit-03/contract.log` |
| Python unit，含最后运行的 G2 单测 | 3,698 passed | `final-python-unit-03/` 的其余 18 组 |
| PostgreSQL integration | 670 passed | `final-postgres-03/`，11 组 |
| 前端 Vitest | 208 passed | `final-frontend-03/vitest.log` |
| TypeScript / Vite build | 均 exit 0 | `final-frontend-03/` |
| Ruff F/E9，覆盖 src / tests / scripts | exit 0 | `logs/ruff-final-03.log` |
| git diff --check | exit 0 | `logs/diff-final-03.log` |
| 从挂载路由重新生成 API 清单并逐字节比对 | 一致 | `api-route-inventory-final-03.md` |

表内路径均相对于 `execution-20261103/`。Python unit/contract 合计 4,029；不把历史失败批次、重叠定向重跑、文档收尾复测或前端测试加进这个数字。`test-results.json` 保留各次原始结果，不能把后来的修复改写成旧批次当时通过。

统一 runner 为 `bin/run-tests`：flock 串行、每批 2 GiB memory / 0 swap cgroup 和 timeout；资源隔离失败不回退为无界执行。PostgreSQL 使用独立 `127.0.0.1:55432` PG18 和专用 NOSUPERUSER / NOREPLICATION / NOBYPASSRLS 账号；integration 显式启用 `-m integration`，loopback 设置 NO_PROXY，使用随机隔离库，不连接系统 :5432 或应用库。

前端使用单 worker Vitest；构建只写 `/tmp/aich-fe-build`，不覆盖服务中的 dist。最终构建三个文件的 SHA-256 与实际浏览器 smoke 使用的产物一致，见 `logs/browser-bundle-match-final-03.log`；旧构建与日志独立留档。

### 浏览器、跨域复核与集成修正

- 实际 Chromium 对 Overview / Crawl 执行 light / dark、1440×1000 / 390×844 的四个独立 fixture-only context，产出八张截图；键盘导航后的 h1 焦点、当前导航、主题和文档级横向溢出检查均通过，无 console/page/network 错误或警告。人工查看了其中四张代表截图；证据为 `browser-smoke/run-01/results.json` 与 `browser-smoke/manual-review.json`。这不是连接真实后端的 E2E、所有页面的视觉审计或完整无障碍认证。
- 独立复核发现的 Recompute queryFn 污染、人工 label receipt 被迟到 GET 覆盖、已保存 Capture 回执 HTTP 分类和 replay 损坏 graph 的 HTTP 边界均已修正并经过对应回归；实际 RowPage 的测试替身迁移也已完成。额外补充了 GET/POST 仅 url_kind 变化和真实 Artifact SDK stage 的集成覆盖；事务回滚证明的是数据库 metadata，不是 append-only pack 的物理截断。
- 首轮完整 PostgreSQL 门禁为 666 passed / 4 failed：三项由 package API 测试 fixture 漏 seed 必需的 authoring policy singleton 引起，另一项错误地在公共 identity normalizer 上断言 Capture 元数据的 255 字符上限。前者仅补正常 bootstrap 的既有默认值；后者先构造真实 FetchRequest，再进入 identity/persistence，保留三类非法输入及全部零写入断言。没有放宽原业务断言、添加生产 fallback，或把 255 限制加回公共 normalizer。
- 第二轮完整 unit/contract 为 4,026 passed / 1 failed：进程已消失时，测试辅助函数读取 `/proc/<pid>/stat` 遇到 ProcessLookupError。只修正辅助函数对进程消失的判断，并新增两个确定性回归；生产进程清理、原超时、取消与回收断言不变。第三轮完整门禁通过，前两轮失败日志保留。

### 处置、证据与剩余限制

200 条发现的原始身份与取舍保留：198 条归入 14 个工作包，2 条按决定排除。处置包括实施、合并、保持、部分实施与文档修正，不等于制造 198 次源码修改。最终台账的“处置已记录；所属自动化门禁通过”表示有明确处置且相关完整测试集合通过，不表示每条原始 verifier、性能收益或所有跨组件组合场景都已有独立动态证明。历史 owner 报告的未验证/待交接措辞保留为原始证据，后续交接闭环与最终验证另行关联。

已有组件、API 和 Runtime 测试不等同于所有组合链路都经过端到端验证；真实开发代理链、Runtime 可见性到 HTTP Stop 的完整组合、真实 App 与 Site AI/Review 刷新组合、部分 malformed-success 到 Accept gating 的组合等覆盖限制继续保留，详见 `reports/acceptance-readiness.json` 的 coverage limits 和各独立复核报告。最终完整门禁已覆盖当前实际存在的测试路径；该历史 readiness 快照中的“最终门禁尚未运行”不再代表当前状态。没有执行负载/压力或性能 benchmark，不声称延迟、吞吐量或容量提升已经实测。

范围证据见 `reports/scope-verification.json` 与 `execution-20261103/pre-closeout-integrity.json`：AGENTS.md、GLOBAL_NOTES 与脚本设计原则和原冻结副本逐字节一致；HEAD 未变化。排除路径的初始及核验时 Git 状态集合一致，但初始快照未覆盖实验代码、benchmark、冻结实验输入、served dist、私有指令或运行状态，不能据此认证这些目录的内容全部未变。本轮没有对这些排除内容执行修改或清理，也没有补造缺失的初始字节清单。

修订后的 `r2-be-io-9` 明确排除了一项独立既有问题：显式 POST 的 `CaptureRequestRunner.submit` 仍可能直接持久化原始 Content-Type，而非请求 identity 的规范化值。该问题保留在 W10/W12 报告中，未混入本轮 normalizer 合并，也未为此扩大 schema、boundary 或重放语义的修改范围。

完整门禁之后仅收尾本文的验收说明与生成台账，另做 contract 和 diff 检查，并记录相对冻结快照仅本文变化的 source delta。收尾证据与完整门禁分开保存，不把文档更新后的工作树冒充原冻结快照。

<!-- FINDING_LEDGER_START -->
## 逐条处置台账

本表从本轮 manifest 生成。处置是实施范围，验证状态是证据状态；两者不得混同。各条的完整复核、保留边界、修改文件与证据见原审计目录的 manifest 和工作包报告。

| ID | 工作包 | 发现 | 实际处置 | 验证状态 |
|---|---|---|---|---|
| `fe-shell-1` | W01 | QueryState 和 CursorLoadMore 改为直接接收 query 对象，修复后台刷新失败时内容被卸载（包括 LLM 配置未保存的草稿丢失） | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-2` | W01 | package_ui 的 validate_settings 拒绝可选数值字段的 null，含此类字段的设置表单无法保存 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-3` | W01 | 用 TanStack 原生的 staleTime 'static' 替代 meta.pinned、isLiveQuery 和 ROUTES.queryRoots | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-4` | W01 | client.ts 把 FastAPI 422 校验数组原样 JSON.stringify，LLM 配置保存和预览时会把整份输入回显给用户 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-5` | W01 | display counts 的重算在两处重复实现，顶栏 Refresh 通过 meta 回调触发的重算可能被请求去重吞掉 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-6` | W01 | 合并 Panel 与 PageSection、pill 与 StatusBadge、statusTone 与 toneFor：只保留一个区块组件、一个徽章，以及一张按真实枚举编写的色表 | merged | 处置已记录；所属自动化门禁通过 |
| `fe-shell-7` | W01 | app.css 缺少 .muted 和 .error 规则，约 20 处说明文字和 3 条错误提示没有样式；.small 被用在段落上；另有死规则和重复规则 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-8` | W01 | 应用外壳的可访问性和导航缺陷：时间戳每 2.5 秒被播报一次，导航没有 aria-current，换页不更新标题、不复位滚动和焦点 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-9` | W01 | package_ui 共享页面：main 整体设为 aria-live、保存成功的结果会被随后的读取失败覆盖、宿主错误码原样显示 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-10` | W01 | 主题只有一个使用者却套了一层 Context/Provider，并且首帧按浅色渲染，暗色用户刷新时会闪一下浅色 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-shell-11` | W01 | 删除透传层和死分支：Page 别名、App 别名、只服务一个 feature 的 shared/api 模块，以及 formatPercent 的大于 1 分支 | partial_owned_cleanup_implemented_W05_capture_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `x-structure-1` | W01 | 前端并存两套状态色调、徽章和区块组件，词表与后端枚举对不上，同一状态在不同页面颜色不一致 | implemented | 处置已记录；所属自动化门禁通过 |
| `x-structure-8` | W01 | 前端 shared 中有只被单个 feature 使用的模块和放错位置的工具函数，还有多余的 no-store 请求变体和一个派生状态 effect | partial_owned_shared_cleanup_implemented_W05_archive_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `gap-10` | W01 | 选中态只靠 className 表达，读屏不可感知；Review 页签声明了 tab 角色，却没有 tabpanel 和方向键 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-1` | W02 | 失败的 create/repair 任务保留了可恢复的工作区，但 job_payload 从不给出 resume，文档写明的恢复入口在控制台无法使用 | implemented frontend; integrated with W07 backend contract | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-2` | W02 | 任务类 mutation 让整棵 site-ai 树失效，JobList 联动又刷新一遍，首屏也重复读取 domains 和 packages | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-3` | W02 | 候选源码与 package 源码浏览各写了一套查询链；切换来源时先用旧路径请求；翻页或后台刷新失败时，已加载内容被错误框盖住 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-4` | W02 | 任务列表、默认选中和详情轮询分散在三个组件：同一任务每 2.5 秒读两次，切换任务时沿用上一任务的修改说明，删除后留下幽灵任务 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-5` | W02 | 自动审核（llm/none）期间页面仍显示人工 Accept/Reject/Modify 且不轮询，人工点击会挂起到整次运行结束再返回 409 | implemented frontend; integrated with W07 ownership contract | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-6` | W02 | GLOBAL_NOTES 审核列表无条件每 2.5 秒轮询，空闲时也让顶部状态在 Refreshing 和 Live 之间闪烁 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-7` | W02 | LLM 配置草稿只在挂载时取一次服务端值，可能用旧值覆盖外部恢复的配置；baseline、saved 和 7 处 structuredClone 冗余 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-8` | W02 | Authoring policy 每次保存成功都整表重新挂载，保存期间全部输入框禁用，从一个字段切到下一个字段时会丢焦点 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-9` | W02 | ApexWorkflow 的 package 详情查询失败时不显示错误，Start 一直禁用；select 也被这个与它无关的查询阻塞 | implemented including shared domain types/helpers | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-10` | W02 | 文档要求展示的 runtime_error、runtime_paused、has_writer 和 current revision 在前端未声明或未展示；另有若干 TS 字段和 API 参数无人使用 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-11` | W02 | pages.ts 有重复 helper、只做转调的包装，以及被其他检查蕴含或只校验宿主常量的检查 | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-12` | W02 | PackageRegistry 的删除禁用条件与后端不一致；激活后 revision 变化，Retry 无法恢复；默认选中靠 effect | implemented | 处置已记录；所属自动化门禁通过 |
| `fe-siteai-13` | W02 | Console 读路径冗余：package 详情跑 5 条 SQL，分页结果经三层容器搬运，GLOBAL_NOTES 审核逻辑写在 HTTP 层，前端重复后端的场景规则文本 | implemented query/routes/frontend; W07 console integration delivered and notes slice remains W07-owned | 处置已记录；所属自动化门禁通过 |
| `api-surface-2` | W02 | 任务列表每 2.5 秒轮询都携带完整 runtime_error，界面却从不显示；GLOBAL_NOTES 待审列表无条件每 2.5 秒轮询 | implemented frontend; W07 lightweight backend split delivered | 处置已记录；所属自动化门禁通过 |
| `gap-2` | W03 | 审核卡片没有固定：30 秒自动刷新或自动 LLM 标注改变排序后，正在阅读的卡片会被静默替换，键盘快捷键可能标到另一页 | implemented | 处置已记录；所属自动化门禁通过 |
| `gap-3` | W03 | CurrentLabel 的 Correct to abstain 要么必然报错，要么什么都没改却提示 Label updated | implemented | 处置已记录；所属自动化门禁通过 |
| `gap-4` | W03 | 切换 Review 页签会卸载 TopicPageReview：LLM batch cursor 和 Blind mode 丢失，之后再运行会把已经 abstain 的页面重新发给 LLM | implemented | 处置已记录；所属自动化门禁通过 |
| `gap-7` | W03 | /review 的 30 秒自动刷新让每条已加载队列项重新读取 artifact 并重做特征抽取 | implemented_shared_refresh_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `gap-8` | W03 | CurrentLabel/TopicPageReview 中的残留状态：correctionItem 链只在加载前的瞬间起作用，单元素的历史列表做恒真比较，键盘 effect 每次渲染都重新订阅 | implemented | 处置已记录；所属自动化门禁通过 |
| `gap-13` | W03 | 术语候选页：每个候选的原始 JSON 默认展开，按钮不反映 pin/veto 状态，一个决定挂起时锁住全部候选 | implemented_approved_term_ui_subset | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-1` | W03 | c18d7b2 改写了页面标签投影：E1 未知时 weak/irrelevant 会降低或清零已有 V，与两份文档的规定相反 | documentation_handoff_completed_projection_preserved | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-2` | W03 | 人工与 LLM 标签的权威规则在文档间互相矛盾；在途的 LLM 结果会覆盖同一 Capture 上更晚做出的人工判断 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-3` | W03 | 队列表单的 discovery 默认值固定为 unknown：快捷键或按钮标注会静默抹掉已有的 LLM discovery 判断和模型预测的 discovery_score | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-4` | W03 | 队列每条都内嵌完整页面证据，当前卡片的证据又由 /labels/{url_id} 重算一遍：改为轻量队列，加一个卡片与 CurrentLabel 共用的 per-URL 查询 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-5` | W03 | 手动 LLM batch 中一页的 Capture 变化就会让整批 409 中止：在途调用照付费用后被丢弃，cursor 不前进；切换页签后还能再启动一批重叠的 batch | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-6` | W03 | 人工标签写路径：abstain+unknown 是一次服务端什么都不做的往返；回执 6 个字段只有 persisted 被读，且可由请求推出；每次标注后同一 URL 的证据被 /labels 重建两次 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-7` | W03 | TopicPageReview 与 CurrentLabel 各写了一套标签表单和 mutation：CurrentLabel 的回调读渲染时的 urlId，可能让错误的 key 失效；409 只刷新其中一边 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-8` | W03 | 焦点停在任何 select 上时快捷键全部失效：用鼠标选 discovery 或切换卡片后，按 1–4 或 S/W/I/A 没有反应；快捷键也不在文档里 | implemented_approved_shortcut_semantics | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-9` | W03 | Term Candidates 固定只取前 50 条且不提示总数：最多 512 条人工决定和 4096 个启用词中的大部分在控制台看不到，也无法 clear | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-10` | W03 | Learning Status 丢掉了后端给出的 error_kind：invalid checkpoint 和不可用的 policy 只显示一排「Not recorded」或「Unavailable」；policy 的五个开关重复同一个三元表达式 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-11` | W03 | LLM batch 回执中的 items、requested_limit、processed_count、has_more 没有生产读者；服务端为保持 items 顺序维护占位下标，并做四遍求和 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-12` | W03 | review.py 中防御不可能出现的情形，以及只服务测试的参数 | implemented_corrected_simplifications | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-13` | W03 | review 前端重复检查服务端已保证的事实；队列中过期的 discovery 选择会让 abstain 必然失败 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-review-14` | W03 | 几处测试不可能失败或只复述实现：前后端都用伪造数据断言 status「不显示实时计数」，而真实接口正在返回 runtime 块 | implemented_with_real_boundary_coverage | 处置已记录；所属自动化门禁通过 |
| `be-learning-2` | W03 | 每次人工标注成功后，按钮要等整条已加载队列重建完全部证据才解锁 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-learning-8` | W03 | 审核 payload 中有前端不读的字段；/labels/{url_id} 对同一 URL 做两次相同的身份 join | implemented | 处置已记录；所属自动化门禁通过 |
| `be-learning-11` | W03 | 审核链路的转发层：TopicReviewService 的两个词项方法、7 行的 authoritative_labels.py，以及已过时的词项接口文档 | implemented_documentation_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-2` | W04 | Frontier Retry 不管是否入队都提示 queued again：路由丢弃 enqueue_fast 的结果，列表也不显示 admitted | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-4` | W04 | 规模统计的标签与口径不符：eligible 只是 total 减 suppressed，Overview 却显示为绿色的“N ready”；updating 把故障暂停和没有发布的 package 也算进去 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-6` | W04 | FrontierState 把 Frontier 和 Domains 两块无关面板塞进一个组件；域名徽章重复显示 select 已有的 status，却不显示后端已算好的 route_state；capture 子列表没有标题，也不能关闭 | implemented; W02 shared domain integration complete | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-8` | W04 | 10 处列表重复同一套 useInfiniteQuery 选项和 useMemo(flattenCursorPages)；域名列表查询在 Crawl 和 Site AI 各定义了一遍 | implemented across owners; all cursor consumers and call-time domain lookup integrated | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-9` | W04 | Crawl 的行内操作共用一个 isPending：操作一行会锁住所有行；成功后不等刷新就解锁，域名 select 弹回旧值，计划开关连点会得到 409 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-10` | W04 | Manual Capture 用 mutation 读取请求状态：排队中的请求不会自动更新，30 秒自动刷新也覆盖不到，只能反复点 Check | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-11` | W04 | operator-console.md 描述的 process_url(request, analyze=True) 和“仅归档模式”在代码中不存在 | documentation_only_completed_by_doc_owners_not_W04 | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-12` | W04 | Overview 的 Site AI Packages 面板只列最新 8 个 package，与 Site AI 页的完整列表重复，每次轮询多跑 3 条查询 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-13` | W04 | Archive/Crawl/Overview 中按宽松类型写的死兜底：后端一定会返回的字段被声明为可选，再用 ?? 补默认值 | implemented owned portions; overlapping Archive portion observed in W05 implementation | 处置已记录；所属自动化门禁通过 |
| `gap-1` | W04 | 手动采集失败时回执（含 request_id）无法到达页面：Check request 按钮不出现，结果条停在上一次请求，toast 显示原始 JSON | implemented | 处置已记录；所属自动化门禁通过 |
| `gap-11` | W04 | Crawl 区的 mutation 丢弃回执后整表重取：计划 PATCH 已返回更新后的行；ManualCapture 在 pending 回执和每次 Check 时都让 frontier 失效 | implemented corrected scope | 处置已记录；所属自动化门禁通过 |
| `api-surface-4` | W04 | POST /api/archive/captures 的回执有两种形状，前端被迫同时判断 status 与 state；路由重复了 submit 的校验 | implemented | 处置已记录；所属自动化门禁通过 |
| `api-surface-5` | W04 | 黑名单状态在控制台既看不到也无法解除；解除路径绕过 WorkflowService 直接写库 | implemented across owners; redundant GET removed and POST/DELETE preserved | 处置已记录；所属自动化门禁通过 |
| `api-surface-6` | W04 | 查看和停止脚本运行只有一条无人调用的 HTTP 入口；Overview 重复组装 readiness 并改了字段名；多份文档仍指向 /health | implemented_code_documentation_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `api-surface-9` | W04 | Frontier 分页与 retry/suppress 回执返回 11 个无人读取的字段，并多跑 capture 查询；suppress 的 body 没有类型和长度限制 | implemented | 处置已记录；所属自动化门禁通过 |
| `api-surface-13` | W04 | 域名 capture 分页每页都构造一个无人读取的 domain 对象，多出一次 policy 读取和一次路由查询 | integrated_by_other_owner_main_unit_evidence_recorded_W04_tests_unrun | 处置已记录；所属自动化门禁通过 |
| `be-core-2` | W04 | 运维控制台缺少文档承诺的 Runtime 状态卡与停止入口，schema 未就绪原因也未展示 | merged and implemented with api-surface-6 | 处置已记录；所属自动化门禁通过 |
| `x-structure-9` | W04 | overview 端点重新包装 readiness 快照并改名字段；package 行由一个 16 行的转发模块重新挑选 package_payload 已有的字段 | merged; readiness reuse implemented, package DTO reuse superseded by deletion | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-10` | W04 | capture_requests 未写入持久化原则：state/method 用字符串列和字符串谓词索引，created_at 无人读，POST body 无上限整段入库 | implemented_code_integration_persistence_doc_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-1` | W05 | Archive 搜索框按占位符粘贴完整 URL 永远查不到；POST identity 只显示内部 Content-Type 编号 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-3` | W05 | Archive replay：目标秒每按一次键就重载 iframe，时间戳靠 effect 从选中项派生，失败的 capture 也去加载 replay 并显示 422 JSON | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-5` | W05 | Archive 的检索条件和选中项只存在组件 state：切换页面、刷新、后退都会清空，其他页面也无法链接到某个 URL 的时间线 | preserved_per_explicit_decision | 处置已记录；所属自动化门禁通过 |
| `r2-fe-ops-7` | W05 | GET/POST capture 流的合并分页实现了两遍：history 和域名 captures 用不同的 cursor、相反的同秒顺序，evidence 工具还有第三种 | resolved_by_identity_simplification_with_existing_orders_preserved | 处置已记录；所属自动化门禁通过 |
| `gap-5` | W05 | Archive 选中态只比较 URL：共享 URL 的 GET/POST identity 同时高亮，时间线也不按所点 identity 的 kind 取历史 | implemented | 处置已记录；所属自动化门禁通过 |
| `api-surface-3` | W05 | Archive 的 Capture Detail 为历史条目里已有的数据再发一次 /api/captures 请求 | implemented | 处置已记录；所属自动化门禁通过 |
| `api-surface-7` | W05 | 后端已有的过滤和搜索前端没有用上：时间线忽略搜索条件，主域选择只能逐页加载，package 列表不显示故障暂停 | archive_slice_implemented_other_slices_owner_integrated | 处置已记录；所属自动化门禁通过 |
| `x-structure-3` | W05 | /api/archive/history 逐项计算 replay_url 并返回 identities，生产代码和前端都没有读取 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-2` | W05 | Archive 搜索框提示输入完整 URL，但后端按 apex/subdomain/path 三列分别 ILIKE，完整 URL 或带子域的主机名永远搜不到 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `api-surface-1` | W06 | 约 6 条无 body 或可选 body 的写路由可被跨站简单请求触发；Origin 校验只在 operator 与 frontend action 各写了一份 | implemented_application_boundary_proxy_owner_fixtures_integrated_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `api-surface-8` | W06 | CursorError 的 HTTP 映射在 8 处路由重复 try/except，可以由一个 exception handler 统一 | implemented_central_handler_completed_owner_migrations_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `api-surface-10` | W06 | SiteAiConsoleService 的命令方法大多是纯转发；请求形状错误经 WorkflowInvariantError 变成了 409 | partial_request_model_scope_implemented_console_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `api-surface-11` | W06 | 同一类 package 调用异常在 4 个路由中映射成不同状态码；错误 detail 有 4 种形状，而消费方只按状态码分支 | implemented_http_matrix_archive_runtime_handoffs_closed_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `api-surface-14` | W06 | 请求校验和资源获取散落在路由里：未定型的 body、手写枚举检查、重复的 Annotated 类型、绕过 app_resources | partial_shared_resource_body_scope_implemented_business_model_handoffs_closed | 处置已记录；所属自动化门禁通过 |
| `api-surface-15` | W06 | 零散死代码：无人读取的字段、恒真条件、重复常量、需要 Python 3.12 的 type 语句、CLI 的 FastAPI 依赖、时间字段格式与命名不统一 | partial_origin_cli_layering_implemented_retained_fields_preserved_cross_owner_cleanup_closed | 处置已记录；所属自动化门禁通过 |
| `be-core-4` | W06 | CLI 分发收敛为一张命令表，合并离线小模块，删除不可达分支和 10-23 记录已删除却仍残留的 getattr | implemented_main_unit_contract_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-5` | W06 | replay-capture 把非 UTF-8 的归档字节按 UTF-8 替换解码，输出损坏 | implemented_main_unit_contract_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-6` | W06 | AppResources 装配：删除 session_scope 透传、topic profile 只读取一次、修正类型与导出位置 | implemented_assembly_authoring_factory_handoff_closed_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-7` | W06 | 部署文档与 .env.example 的 LLM 配置和 /health 描述已过时 | documentation_only_handoff_completed_by_main | 处置已记录；所属自动化门禁通过 |
| `be-core-8` | W06 | requires-python >=3.11 与 api/origin.py 中 3.12 才支持的 type 语句冲突 | implemented_main_unit_contract_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-12` | W06 | maintenance 用两条查询读同一批未完成 LlmJob，并重复 app.py 的 package store 装配 | implemented_corrected_query_subset_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-13` | W06 | API 读取 app.state.resources 的方式不统一：deps 多余的 getattr，部分路由在资源缺失时返回 500 | partial_shared_operator_resource_scope_implemented_topic_review_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `x-structure-4` | W06 | live CLI 为取 url_identity.canonical_origin 而经 api/origin.py 加载 FastAPI；origin.py 还重做了 canonical_origin 已有的校验和端口归一 | implemented_origin_cli_package_render_normalization_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `x-structure-10` | W06 | tests/contract 中有两个文件实际是普通单元测试；tests/unit/scheduler 对应的源码目录已不存在 | implemented_test_relocation_duplicate_removal_doc_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `x-structure-12` | W06 | re-export 的包 __init__ 与直接导入子模块两种写法混用，另有空 __all__ 样板、一个以私有名导出的单函数模块，以及 contract.py 与 contracts.py 两个近名模块 | implemented_cli_output_consolidation_retained_facades_and_contract_name | 处置已记录；所属自动化门禁通过 |
| `x-structure-13` | W06 | read_bounded_request_body 的可选参数 invalid_content_length_detail 让两处调用对非法 Content-Length 的处理不同，而这个分支在 uvicorn 下到达不了 | implemented_body_helper_frontend_caller_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-authoring-1` | W07 | bootstrap 用 model_copy 绕过 CLIProfile 校验，非法 env 写入数据库后，所有策略读取都会失败；adapter 默认值与 effort 词表在多处重复 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `be-authoring-2` | W07 | 缓存的 EXISTING 决定在目标包被暂停或失去发布提交后不会失效，job 每秒被重新 claim，并无声地失败到重启为止 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-authoring-3` | W07 | store.transition 是任意列写入器，jobs.py 借它在 store 外拼状态机规则；runtime_failure_batches 在 store 外重写 runtime_error | implemented_minimal_option | 处置已记录；所属自动化门禁通过 |
| `be-authoring-4` | W07 | authoring preflight：adapter 分支在生产中永远是 None，“ready”占位原因会混进 not_ready 消息，topic 检查在 factory 外挂一次、在 gate 再做一次，下游还层层防 None | implemented_with_cross_package_integration | 处置已记录；所属自动化门禁通过 |
| `be-authoring-5` | W07 | Discovery/Control envelope 到 job_models 的一对一翻译层，复制了 wire 协议 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-authoring-6` | W07 | Package 0 的“有效 revision”规则在 7 处手写，resume_current 中还有一个恒真的比较 | implemented_corrected_scope | 处置已记录；所属自动化门禁通过 |
| `be-authoring-7` | W07 | SITE_NOTES.md 必需规则在 host 和候选工具中各写一份，工具里还是硬编码文件名 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-authoring-8` | W07 | service._run_turn 和 _completed_predecessor 中有被覆盖的参数、重复分支和多余的默认值 | implemented_corrected_scope | 处置已记录；所属自动化门禁通过 |
| `be-authoring-9` | W07 | GlobalNotesReview 的 decision、reject 和 _require_pending 在生产中没有读者 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `be-authoring-10` | W07 | 执行策略的 effort 词表和 scene 能力在后端、前端 wire 上多处重复，session_supported 与 review_supported 恒相等 | implemented_merged_backend_contract | 处置已记录；所属自动化门禁通过 |
| `be-authoring-11` | W07 | PostgresApexThrottle 与 PackageRuntime 的装配在 app、candidate_validation、testing 三处手写 | implemented_cross_package_throttle_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `be-authoring-12` | W07 | jobs.py 和 store.py 的零碎冗余：_has_capacity 的 waiting 分支、_create_job 显式写 ORM 默认值、不必要的函数内导入 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-authoring-13` | W07 | evidence 工具三次重复 engine 生命周期；proxy_pool 的 load_routes 有死参数，代理变量名重复，sys.path 写法与另一个工具不一致 | implemented | 处置已记录；所属自动化门禁通过 |
| `be-authoring-14` | W07 | sdk_reference 的 types 主题对同一组 record 做两遍反射 | implemented | 处置已记录；所属自动化门禁通过 |
| `api-surface-12` | W07 | GLOBAL_NOTES 审核的状态迁移写在路由里，直接操作 AuthoringService 的内部字典和锁 | implemented_merged | 处置已记录；所属自动化门禁通过 |
| `x-structure-2` | W07 | 首次 bootstrap 的 LLM 默认值分散在三个文件，config 反向依赖 authoring；model_copy 跳过校验，错误的环境值会把非法策略写进数据库，之后 /llm-config 和所有 LLM 调用都会失败 | implemented_merged_minimal_option | 处置已记录；所属自动化门禁通过 |
| `be-packages-1` | W08 | frontend action/read 在整个 package 调用期间一直占着请求 Session 的事务和连接 | implemented_main_unit_and_final_integration_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-2` | W08 | lifecycle 的 commit 标志和 activation 意图经 Invocation 跨进程传递，还让 packages 反向依赖 authoring.store | implemented_with_confirmed_authoring_handoff_partially_verified_by_main | 处置已记录；所属自动化门禁通过 |
| `be-packages-3` | W08 | frontend 调用逐类列举异常，宿主后处理失败和结算失败会变成没有安全头的裸 500 | merged_with_W06_http_boundary_implemented_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-4` | W08 | frontend 路由的重定向拼装重复，FrontendRuntime 持有 package_runtime 只是为了让 API 层取用 | implemented_confirmed_assembly_handoffs_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-5` | W08 | validate 在宿主已完成完整结构检查之后，Cell 内又解析一遍 frontend.json | implemented_main_unit_package_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-6` | W08 | 同一套 URL 准入路由策略实现了两份，apex_packages 已没有生产调用者 | implemented_DirectUrls_handoff_closed_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-7` | W08 | RouteReader 每次 process_url 都多查一次 apex 主机名，而请求本身已经带着它 | implemented_main_unit_package_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-8` | W08 | PackageRuntime.call 与 _lifecycle 重复同一套运行登记和清理骨架 | implemented_main_runtime_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-9` | W08 | frontend 静态资源整块读入内存再返回，不支持流式和 Range | retained_no_static_delivery_change | 处置已记录；所属自动化门禁通过 |
| `be-packages-10` | W08 | SDK 的 Call.memo 只为缓存 status_lineage，与宿主按 operation 的缓存重复，aio 路径还绕过了它 | implemented_after_W09_release_partially_verified_by_main | 处置已记录；所属自动化门禁通过 |
| `be-packages-11` | W08 | console 与 frontend 物化各写了一份相对路径校验，package_record 没有复用列表的批量计数 | implemented_console_owner_handoffs_closed_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-12` | W08 | ProductionRunEnvironment 在一次 operation 内重复推导同一请求，_is_child 与 _parent 冗余 | implemented_W10_analysis_overlap_integrated_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-13` | W08 | Cell 的别名属性、未使用的 ready pid，以及宿主直接写 SDK 私有的 _tasks | implemented_main_unit_package_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-packages-14` | W08 | operator-console.md 中运行快照的入口、字段和串行描述与实现不符 | documentation_only_handoff_completed_by_doc_owners | 处置已记录；所属自动化门禁通过 |
| `be-learning-1` | W09 | learning policy 无效时 serve 启动崩溃（09-24 修复已回归）；状态只给出 PolicyError 类名 | implemented_startup_degradation_frontend_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `be-learning-3` | W09 | lexicon.json、sampling.json 和模型 checkpoint 的恢复失败处理互相矛盾：一处不匹配会关掉整套词表和 LLM 标注，另一处会让服务起不来 | implemented_approved_lexicon_fallback_only | 处置已记录；所属自动化门禁通过 |
| `be-learning-4` | W09 | runtime、FastFeedbackLearner、matcher 和 review 在构造后靠 setter 互相绑定；生产路径到不了 submit_discovery 的内联结算分支 | implemented_corrected_composition_simplification | 处置已记录；所属自动化门禁通过 |
| `be-learning-5` | W09 | runtime 全局锁内的重复工作：词典分数表在每次观察后整表重算，特征键重复解码，词退役时同步重写 checkpoint | implemented_verified_lexical_fusion_subset | 处置已记录；所属自动化门禁通过 |
| `be-learning-6` | W09 | /api/topic-review/status 返回文档明确排除、前端也不读的实时 runtime 块，并为此在锁内重建 calibration 报告 | implemented_durable_snapshot_route_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `be-learning-7` | W09 | checkpoint header 有三份同构表示：header dict、15 字段的 FamilyCheckpointSummary、status dict；save_family 的返回值只有测试读 | implemented_checkpoint_projection_frontend_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `be-learning-9` | W09 | calibration 和 model 层有无人读的状态与入口：last_model_update_count、bin_count、reset()、observe_update 的返回值、ModelFamilies.discard_features | implemented_dead_state_and_entrypoint_cleanup | 处置已记录；所属自动化门禁通过 |
| `be-learning-10` | W09 | status_lineage 每次 process 调用都在 runtime 锁内构建无人读取的 families；aggregate_power 无读者；SDK 重写了一份 LearningMode 判断 | implemented_approved_lineage_cleanup | 处置已记录；所属自动化门禁通过 |
| `be-learning-12` | W09 | 特征 family 编码有两份字面量来源，并有别名、转出口和无人使用的 RESERVED_7 | implemented_shared_feature_constants | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-1` | W10 | operator 的 seed 以 propagate=True 调用显式请求：任一 seed 的 package 异常都会让整次 seed-topic/run-topic 返回 503，已完成的阶段结果全部丢失 | implemented_main_seed_capture_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-2` | W10 | 进入 pending 的显式请求只由 CrawlPool 的 capture lane 重试：关闭后台抓取或 operator 持锁运行时永不重跑，同一 GET URL 也被 frontier 永久排除 | implemented_main_manual_capture_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-3` | W10 | frontier 与显式请求各写一遍“调用→分类→结算→兜底”：call_failure 之后的映射重复两份，状态用词不一致，CallDeferred 出口漏掉 fast ticket 清理 | implemented_main_processing_settlement_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-4` | W10 | frontier 调度参数有三重表示：FrontierRoundStats 与 RoundThresholdController 同构，SweepPolicy 被拆成两份 Parameters 再包成闭包，09-24 的统一只完成一半 | merged_W06_startup_guard_compatibility_preserved | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-5` | W10 | 每次 completed 结算都在 apex 行锁内先查黑名单和未完成 job，然后才做只需一次读取的阈值判断；package 0 不计 failure 的规则写了两份 | merged_W07_method_with_W10_regression | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-6` | W10 | 10-21 删除 Package 0 黑名单 RPC 后，SDK 的 url_blacklist.matches 已无调用者；crawl/blacklist.py 又另写了一份黑名单判断 | implemented_main_sdk_routing_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-7` | W10 | crawl/analysis 把只有一个调用者的线性流程拆成三个模仿 hook 的函数，用 UrlProcessState 传值，同一条件判断两到三次 | implemented_main_host_analysis_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-8` | W10 | Frontier 的 Retry 一律提示“queued again”：后端丢弃 enqueue_fast 的结果，资源/附件 URL 即使入队也会在派发时被排除 | merged_W04_retry_UI_API_and_fast_ingress | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-9` | W10 | frontier、console 与 g4 文档仍描述已删除的 rollover CAS/读回、“timeout 不计失败”、单 FIFO 串行以及不存在的 analyze/仅归档模式 | documentation_handoffs_completed_by_doc_owners_W10_source_facts_preserved | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-10` | W10 | PeriodicTaskRunner 的小冗余：deadline 预检重复 Runtime 已有的检查，_outcome 靠位置参数把路由状态塞进 reason_code，与 frontier 重复一份 bounded-error helper | implemented_main_runtime_periodic_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-crawl-11` | W10 | CrawlPool、ResidentCoordinator 和两个 runner 的可选协作者只为测试存在；三条 lane 重复同一套轮询骨架，capture lane 还借用了 periodic 的轮询间隔 | implemented_W04_W07_W08_test_handoffs_closed_main_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-1` | W10 | 资源/附件 URL 被响应重判为页面且没有链接预测时，admission 必然抛 ValueError | implemented_merged_with_x_structure_6 | 处置已记录；所属自动化门禁通过 |
| `be-core-3` | W10 | 域名读侧：删除 View 中间层、captures 响应中无人消费的 domain 字段及其两次查询，并修正 q 通配符 | merged_W02_domain_and_W04_overview | 处置已记录；所属自动化门禁通过 |
| `be-core-9` | W10 | admission.py 重复校验已由 pydantic 策略保证的参数和同模块构造的结果 | implemented_merged_with_x_structure_7 | 处置已记录；所属自动化门禁通过 |
| `be-core-10` | W10 | 非页面阈值靠 getattr 拼字符串，且在两个文件中重复实现 | implemented_main_threshold_kind_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `be-core-11` | W10 | link_value、fixed_point、feedback_limits 中只服务 G2 或无消费者的符号 | implemented_with_W03_consumer_migration | 处置已记录；所属自动化门禁通过 |
| `x-structure-5` | W10 | identity 编解码叶子模块对内部的 int、bytes、UUID 做类型和范围自校验；BIGINT 上限定义了三份，另有生产代码不读的常量 | implemented_with_main_graph_overlap_and_W05_caller_release | 处置已记录；所属自动化门禁通过 |
| `x-structure-6` | W10 | observe_response_type 在 learning 不可用时仍传入 trust 和 exploration_bonus，assess_admission_values 必然抛出 ValueError | implemented_merged_with_be_core_1 | 处置已记录；所属自动化门禁通过 |
| `x-structure-7` | W10 | assess_admission_values 每次调用都重新校验策略已保证的约束，返回对象在生产中只有 probability 被读取 | implemented_merged_with_be_core_9 | 处置已记录；所属自动化门禁通过 |
| `x-structure-11` | W10 | url_identity 公开三个取 apex 的函数，其中两处调用只用 extract_domain_parts 返回值的第一项 | implemented_with_W08_apex_consumer_migration | 处置已记录；所属自动化门禁通过 |
| `gap-9` | W10 | ProcessUrlResult 到结算字段的映射在 frontier runner 与 capture_requests 各写一遍，frontier 路径还重复 isinstance 检查并重写 payload 字段 | implemented_main_frontier_settlement_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `gap-12` | W10 | 同一个 SweepState 有两个序列化器，字段名不同（persisted_cursor 与 cursor）；前端两个类型之一把整数时间声明成 number \| string | merged_W03_status_Review_and_W04_shared_type | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-1` | W11 | 包传入早于项目纪元的 finished_at 时生成负数 Capture ID，之后详情、render、history 游标与前端解析全部拒绝它 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-3` | W11 | Capture 读侧分散在 capture_lookup 五个模块、persistence/graph.py 与 archive/queries.py：kind 分派写了 8 处、跨模块导入私有函数、单条/批量与时间边界逻辑重复，另有不可达分支和无人读取的 X-Archive-Candidate-Count | implemented_with_corrected_owner_and_identity_history_merge | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-4` | W11 | 发现链接时同一批已有 URL 在一个事务内被解析两遍：_read_histories 复制了 url_persistence 的查询与碰撞/状态检查 | implemented_corrected_caller_side_reuse | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-5` | W11 | Artifact 字节完整性校验只在 replay 选择路径执行，archive.read_artifact 不校验摘要也不映射存储错误；store_artifact 绕开 DirectArchive 单独接线 | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-7` | W11 | 持久化文档与代码不一致：已删除的 term candidate 表与约束、UNKNOWN 读取哨兵、IntegrityError 恢复列表、错误码表，以及代码没有兑现的 pack 0 首字节与就绪检查承诺 | implemented_documentation_only | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-8` | W11 | 单个 URL identity 查找有四份实现，history 每次请求重复规范化 URL，url_persistence 四处 isinstance 分支 | implemented_with_obsolete_fan_in_steps_superseded | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-9` | W11 | 归档写入路径的转发层与不可达兜底：CaptureWriteIntent 构造后立即拆回字典，store() 为传 4 个字段重建 FetchRequest，store_failure 的 finished_at 兜底从未触发 | implemented_corrected_proposal | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-11` | W11 | get-or-create 有两套并发写法：域名和 GET URL 用 ON CONFLICT，POST URL 和 Content-Type code 用 SAVEPOINT+IntegrityError，可统一并删除 db/concurrency.py | implemented | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-12` | W11 | 页面与 Worker 两份 replay JS runtime 重复网络包装和 skip 规则；Python srcset 只按空格切分，与 JS 不一致 | implemented_corrected_proposal | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-13` | W11 | reconstruct_persisted_url 的两项主机名预检查被结尾的往返比较完全覆盖；SDK 导出的 persisted_url_identity 在生产代码中无调用且缺 digest | partially_implemented_public_sdk_preserved | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-14` | W11 | 限速窗口的读取与过期判断在 DirectRateLimits.get 与 PostgresApexThrottle.reserve 中各写一份 | implemented_corrected_shared_window_usage_only | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-15` | W11 | ProjectSecond 的 SQL 函数名与纪元字面量、从 0 起的 Identity 主键、URL state 缺失异常各有手写副本 | implemented_without_schema_change | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-2` | W12 | 媒体类型判定在至少 7 处各写一份且口径不一：replay 用子串 'html'/'css' 判定会误改写二进制，并漏掉 application/x-javascript | implemented_merged_replay_classification_scope_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-3` | W12 | Content-Type 缺失、重复或无效时，crawl 把响应嗅探为网页并学习，归档却存成 octet-stream，replay 和 package render 加 nosniff 后浏览器直接下载 | implemented_first_content_type_and_persisted_kind_scope_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-4` | W12 | package render 把归档响应的真实 multipart boundary 换成 MULTIPART_BOUNDARY 常量，正文却未改写；marker 分支在生产路径上只会导致 500 | implemented_exact_render_header_scope_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-5` | W12 | 响应 Content-Type 身份保留源 boundary，与文档「请求和响应使用同一套规范化」矛盾，随机 boundary 会不断消耗仅有的 32,768 个 SMALLINT code | approved_existing_contract_preserved_documentation_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-9` | W12 | request_identity 有两套规范化入口：写入用 255 字符的严格版，POST replay 查找用 1024 字节的宽松版；另有类型别名和不可达分支 | implemented_revised_request_identity_scope_raw_submit_bypass_excluded_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-10` | W12 | DirectHttpClient 的 follow_redirects、trust_env 参数无人传入；'direct' 路由另建一个配置相同的连接池和独立 cookie 会话；隐式 operation 只服务测试 | implemented_explicit_operation_scope_and_owner_fixtures_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-12` | W12 | 浏览器响应保留服务器的 content-encoding、content-length 头，正文却是 UTF-8 的 DOM 序列化；cookies 返回整个浏览器上下文的 jar | implemented_browser_dom_snapshot_header_scope_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-13` | W12 | http_content_type 有不可达分支和没人用的导出；嗅探循环每 64 字节重算一次 URL 与 MIME，并依赖 httpx 私有解码器，其编码表与归档解码不同 | implemented_corrected_transport_replay_simplification_scope_main_frozen_evidence_recorded | 处置已记录；所属自动化门禁通过 |
| `r2-be-archive-db-6` | W12 | Replay 改写按子串判断 html/css，二进制 application/vnd.ms-htmlhelp 会被当作 HTML 改写而损坏；JS 判断另写一份，HTML 媒体类型集合四处重复 | merged_into_implemented_r2-be-io-2 | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-1` | W13 | readable_text 用不补隐式结束标签的 html.parser 二次解析页面，省略 </head>、</p>、</li>、</td> 的合法 HTML 会丢正文或块计数为 0 | implemented_approved_scope | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-6` | W13 | 页面特征抽取对同一段正文重复做 NFKC、ICU 分词和字素切分；lexical_tokens 有 3 个没有调用方使用的参数 | implemented_approved_scope | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-7` | W13 | 页面资格判定在 crawl 的 3 个函数中重复，review 又另写一份；document_text.py 只剩一个函数 | implemented_non_review_scope_W03_review_handoff_closed | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-8` | W13 | readability 信号是约 28 个字段的开放 dict，生产只读其中 10 个；4 个入口重复同样的前置判断，readable_text_and_signal 在仓库内没有生产调用方 | implemented_approved_scope | 处置已记录；所属自动化门禁通过 |
| `r2-be-io-11` | W13 | extract_document_references 的两个 evidence 开关在生产中总是相等，并且同时接收 html 和 document；依赖资源的 semantic_text 没人读；docstring 还指向已删除的 scorer | implemented_approved_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-1` | W14 | 非 deep scope 叠加 data-wa--extract=false 时抽取抛 KeyError，并改写 optional 语义 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-2` | W14 | 非存储 scope 与分隔符在抽取期另行编译渲染，residual 坐标与 render 不一致 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-3` | W14 | robots 放宽把半个 meta 标签包进 opt，induce 结果在自身样本上抽取失败 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-4` | W14 | envelope 候选全部做无损认证，但每组只用第一个；allow_nway_hybrids 恒为 True | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-5` | W14 | shared-markup 精化每轮重算所有没有提案的可精化洞 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-6` | W14 | hybrid 候选的公共 frame 重复计算 6 次，dense 省略分支不可达 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-7` | W14 | 动态锚点匹配对每个候选标签重新 tokenize，两个模式编译器重复遍历 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-8` | W14 | “scope 是否写入父记录”的规则在三个模块重复 6 处，嵌入字段枚举重复两份 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-9` | W14 | derive 保留第二套解释器 evaluate，只供 tool 使用；匹配模式语法重复两份 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-10` | W14 | JSON 对齐在 Plan 中拆成元组又逐次拼回，下游反复做 isinstance 兜底 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-11` | W14 | _validate_authoring 重复检查 codec 解析已经保证的条件 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-12` | W14 | extract.py 内部的近似重复分支与转调函数 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-13` | W14 | oneof 分支的提议流程在 build 与 api 各写了一遍 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-14` | W14 | 跨模块重复的小工具函数与 codec 内部的重复 | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `sdk-tt-15` | W14 | induce 对同一页面重复计算签名、上下文与 token key | implemented_revised_scope | 处置已记录；所属自动化门禁通过 |
| `be-core-14` | — | src 下残留只含 __pycache__ 的空包目录 | excluded | 按决定排除 |
| `gap-6` | — | 55 个 API 路由返回无类型 dict，前端手写约 80 个类型：多轮审计反复发现的「字段无人读或未声明」都源于缺少单一响应合同 | excluded | 按决定排除 |
<!-- FINDING_LEDGER_END -->
