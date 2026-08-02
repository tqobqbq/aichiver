# 需求与框架总览

本文是 WebArchiver 的产品需求和工程约束入口。它回答“系统必须做什么、不能做什么”，不把当前实现反写成需求。当前运行时事实见 `docs/architecture.md`，实现差距见 `docs/current-state-and-architecture-debt.md`。

## 权威与解释规则

- 用户明确指定的需求优先于仓库文档。
- 文档冲突时依次采用：本文、`docs/architecture.md`、`docs/persistence-principles.md`、`docs/repository-structure.md`。
- README 只提供入口，不是独立权威来源；历史设计、研究和逐轮评测不具有规范效力。
- 代码与本文冲突时，应记录为实现债务或先向 owner 确认文档是否过时，不能静默按代码改写需求。
- 审计以当前 dirty working tree 为事实基线，包括 staged、unstaged 和 untracked 文件，不能只看 `HEAD`。

## 产品目标与范围

WebArchiver 是面向论坛、博客和个人站点的 Python-first 归档抓取平台。系统应当：

- 以 PostgreSQL 保存最小的身份、调度、治理和安全协调事实；抓取内容、结构化结果、原始响应和对象是否持久化以及如何持久化，完全由脚本显式选择。
- 支持 requests/httpx 风格采集、Playwright 采集和脚本显式发起的 POST。
- 通过可恢复的 GET frontier 持续发现和重访高价值 URL。
- 让脚本或受治理 route package 承载站点特化的抓取、持久化、发现和渲染逻辑。
- 让 Site-AI 生成可被多个 apex 复用的 package，并经过 package 级 trial、验证和人工审核后启用。
- 对脚本显式选择保存的 archive capture 提供离线回放；没有显式持久化的抓取不产生可回放对象。

浏览器扩展已经删除，不是当前运行面或一期承诺。若未来重新提出扩展采集，必须作为新需求评审，不能从历史代码或文档推导。

## 全局硬约束

- 数据正确性优先于吞吐量、兼容性和表面完整度。
- 脚本能力最大，平台主线最小：站点特化行为和内容存储属于脚本，平台只保留最小身份、调度、治理、隔离和安全协调事实。
- 默认零内容持久化：一次网络抓取可以只在当前执行内存中存在并在执行结束后消失；“成功执行”不得以创建 URL、capture、Artifact、record 或 provenance 为前提。
- 跨边界只返回最小、可验证的结果，不扩张通用 payload 或兼容返回面。
- 脚本没有显式选择持久化时，平台不得用所谓审计、回放、质量或治理需要替脚本自动保存内容；脚本显式持久化时，仍禁止生成错误的 capture、Artifact 或跨记录引用。
- 不追求旧数据模型、旧路由流或旧 Python facade 兼容；必要时可以删除过往数据并按当前 schema 重建。
- 删除持久概念时不得增加同义替代表、影子索引、双写兼容层或按文件注册表。
- 不提供 WARC/WACZ，也不把它们保留为可启用或待实现能力。
- 不添加 GitHub Actions workflow；测试和发布门通过本机命令运行。

## 抓取、内容持久化与回放

- Site-AI 的网络响应、codec 输出和渲染结果默认只存在于当前执行内存中。执行 `capture_url` 或 routed fetch 本身不授权任何持久化。
- 网络抓取不得隐式创建或更新 domain/URL、GET/POST capture、request body、Artifact、统一 record，亦不得隐式建立内容到 package 的 provenance。调度器在抓取前已经拥有的 frontier/domain 事实不属于抓取结果的隐式写入。
- 只有脚本显式调用 `submit_url`、持久 archive-capture API、自定义表 API、`store_artifact` 或其他明确写入能力时，才产生对应 durable effect。脚本可以只保存少量字段、自建新表、保存完整响应，也可以什么都不保存。
- `site_ai_record_views` 必须彻底删除且不得用统一 record index、物化视图、Artifact locator 或其他平台投影替代。平台不得要求每个 package 输出统一 record，也不得替脚本决定表结构、字段语义、JSON/TEXT/二进制表示或保留周期。
- `store_artifact` 是纯显式工具。平台不得自动保存 source-response Artifact、derived useful/batch Artifact、request-body Artifact 或因为 record 大小而强制 Artifact indirection。
- 未选择持久化时，数据库或对象存储不可用不得使一次本可成功的 fetch/codec 执行失败；显式写入则继续受类型、SQL 安全、trial 隔离、事务和引用完整性约束。
- 默认内存处理仍必须有响应字节、记录数量、嵌套深度和执行时间边界；不得把完整响应转存到日志、异常、LLM 上下文或 job JSON 来规避“禁止隐式持久化”。
- Artifact 若被脚本显式创建，只按 `(size_bytes, content_hash)` 复用完全相同的字节。这不是页面内容去重；仍不实现 `content_signature`、SimHash、duplicate reward 或相似页面唯一索引。
- 公开回放和 `render_capture` 只适用于脚本显式创建的 archive capture。其公开身份为 `/render/{unix_seconds}/{original_url:path}`，APP origin 与 REPLAY origin 必须分离；读取只使用已显式保存的数据，匹配失败在本站失败且不得回源。
- 没有显式持久化的执行不承诺按 URL 查询、历史重提取、统一 review、通用渲染、人工 record 标注、恢复原始响应或证明内容由哪个 package 产生。这些是接受的存储换能力取舍，不得靠平台偷偷保存证据补回。

## 域名、URL 与请求身份

- 域名模型保留 `apex_domains` 和 `full_domains`；`full_domains` 指向 apex，apex 自身的 `subdomain` 为 `NULL`。
- GET 与 POST 分表。`get_urls` 是脚本显式提交后的 GET frontier 身份；`post_urls` 仅在脚本显式登记或保存 POST archive capture 时作为无调度语义的 fire-once 端点身份。普通 fetch 不创建二者。
- `get_urls` 身份为 `(full_domain_id, scheme_code, path)`。
- `post_urls` 身份为 `(full_domain_id, scheme_code, path, request_content_type_code)`。
- `path` 包含 query、不含 fragment；HTTP method 由表名承载。
- POST 请求 body 不参与 URL 身份。只有脚本显式选择保存 POST archive capture 时，请求字节才保存为 Artifact，并与规范化 Content-Type 组成 `RequestBody`；响应 Artifact 也是显式 archive capture 的组成部分，而不是发送 POST 的默认副作用。
- POST 只能由脚本显式发起，平台不得将其加入 GET frontier 或自动重试。

## Frontier 与主题学习

- GET 调度保持 id-watermark sweep：按 `get_urls.id` 升序扫描，以持久完成水位恢复，不改成持久优先队列。
- `topic_score` 和在线模型只控制发现阶段的准入；已准入 URL 不按主题分重排。
- fast-feedback lane 可以在普通 FIFO 前执行，但仍受同一准入、安全和限速门约束，且不改变持久 sweep 身份。
- `get_urls` 保存 URL 身份、评分、抑制、seen/attempt/success 时间和最近抓取摘要；不增加持久执行状态机或 claim lease。
- 失败也是本轮完成；本轮不重试，下轮按 sweep 语义自然重访。
- FTRL 特征只来自结构型页面文本和有限 DOM 结构：`head/script/style/noscript/template` 及其后代不贡献文本；不检查 `hidden`、`aria-hidden`、CSS 或 computed style，带这些属性的 `<a>` 按普通 `<a>` 处理。URL、host、path、query、document title 和 aria 属性值不进入模型。
- 平台 transport 必须按规范 apex hostname 共用 PostgreSQL 全局 fixed-window 额度：数据库时钟定义过期，per-apex advisory transaction lock 串行判断，拒绝零 counter 写入，允许时原子 upsert 全部 AND window；不确定故障 fail closed。平台默认 policy 不可放宽，脚本只能加严或添加窗口。直接第三方网络不在平台保证范围内。

## Package、Apex、Trial 与 DDL

- `site_ai_packages` 是唯一 package 注册表和审核单位；`crawler_scripts` 必须彻底删除，不新增 `route_packages`、`package_files`、`executable_scripts` 或其他同义注册表。
- 一条 `site_ai_packages` 记录表示一个实际 package，一个 package 可以被多个 apex 复用。关系方向固定为 `apex_domains.site_ai_package_id -> site_ai_packages.id`；package 不保存 `apex_domain_id` 或 `apex_hostname`。
- package ID 同时确定固定目录 `scripts/site_packages/<package_id>/`。平台不保存 `script_path`、`package_path` 或逐文件数据库身份；运行统一进入包内约定入口，包内路由和文件组织属于 package 实现。
- package 级审核仍须扫描和验证包内全部代码，但只产生一个 package 结论；不得为每个 crawler、codec、router 或 plan 文件建立独立状态、审核行或 trial 计数。
- `site_ai_packages` 不保存 `package_kind`、`predecessor_package_id`、`content_sha256`、package version chain 或 apex 运行统计。平台不承诺 package 内容篡改证明、跨版本 lineage 或通用 rollback。
- `site_ai_packages` 只保留 package 身份、package 生命周期状态、聚合 trial 成功计数、紧凑状态原因和必要时间。现有 `manifest_json`、`contract_json`、`change_plan_json`、`failure_summary_json`、`review_checkpoint_json` 必须删除；不得把相同大对象搬到另一张核心表冒充精简。
- 单个 apex 的网络、站点内容或运行失败只更新该 apex/plan 的状态和计数，不得冻结被其他 apex 共用的 package。只有语法、接口、静态审核或可归因于 package 本身的 trial 失败才能改变 package 状态。
- `script_trials` 和 `site_ai_trial_runs` 必须删除。每次 trial 不保存 capture、Artifact、record 或逐次 trial 行；成功只原子增加 package 聚合计数，package 归因失败则设置失败状态并写紧凑原因。网络、限流、代理、数据库等环境故障不得误判为 package 失败。
- trial 中没有显式写入时只做内存验证；脚本显式写表/Artifact/archive capture 时才进入临时隔离，并在 trial 结束后整体清理。trial 成功不要求存在任何 staging row，也不得晋升 trial 内容作为隐式生产数据。
- package 级 DDL gate 可以读取 package 状态、聚合 trial 成功计数、人工审核状态和显式生产开关；不得读取逐文件审核或逐 capture trial 日志。受控 DDL 继续通过平台 helper，trial schema/restricted role 不得描述成完整 hostile-code 或网络沙箱。

## Site-AI 生成约束

- 生成后端是 CLI agent loop；agent 在仓库外的 run-scoped draft 中直接编写 package，通过确定性 package 级校验后再物化。生成物必须是 apex-neutral 的：当前 apex 通过运行上下文传入，不写入 package 数据库身份。
- package 可以包含 crawler、codec、router 和 plan 文件，但这些只是包内实现，不形成数据库实体。codec 输出可以只在本次执行内存中存在；契约完整性要求约束本次输出，不等于要求长期保存 record。
- codec 漂移处理必须 fail closed；运行时不使用 LLM 仲裁，LLM 只参与离线生成、审查或修复。
- 多形态页面使用确定性的统一 one-of/关系契约；平台的 induce/derive 代码不得替 LLM 提出价值判断。
- LLM 可以拒绝生成站点脚本。拒绝必须是显式、可审查的 job 结果，不能创建假的 `site_ai_packages` 行，也不能用占位或低质量 package 代替。
- 现场探索只作为 LLM 自主选择的 MCP 工具，不是生成主线固定步骤；工具不设置抓取次数预算或本地 pacing，真实发送仍受平台全局 apex policy 约束。
- Site-AI 不使用站点级 `mission`。主题词以结构化代码数据传入，所有站点共用通用 prompt，代理地址和凭据不向模型暴露。
- Luna、xhigh、Pixiv、具体代理设置和评测归档层级只属于当次评测参数，不是持续产品约束。

## 实现与维护入口

- 当前 as-built 架构：`docs/architecture.md`
- 持久化边界：`docs/persistence-principles.md`
- 目录归属：`docs/repository-structure.md`
- 当前明确决定：`docs/review-decisions.md`
- 实现差距：`docs/current-state-and-architecture-debt.md`
- package 与零强制持久化迁移方案：`docs/site-ai-package-storage-simplification-plan.md`
- 未决与已接受未实现事项：`docs/open-questions.md`
- mounted API：`docs/api-route-inventory.md`

新需求先更新本文；实现完成后再同步架构、差距、领域文档和验证测试。不要在历史日志中建立新的规范入口。
