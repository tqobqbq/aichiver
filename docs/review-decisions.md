# 当前明确决策登记

本文只登记已经明确确认、仍然有效的产品与架构决定。它不是历史执行日志，也不通过“取代注”保留旧设计。实现状态以 `docs/architecture.md` 和 `docs/current-state-and-architecture-debt.md` 为准；冲突解释顺序仍是 requirements > architecture (as-built) > persistence > repository。

状态含义：

- **约束**：后续实现和文档不得违反。
- **已落地**：当前 dirty working tree 已实现。
- **未落地**：决定继续有效，但代码尚未满足。
- **已推迟**：不是当前实现目标；未来重启时作为新需求评审。

## 2026-07-25 硬约束

- **约束**：当前 dirty working tree 是事实基线；审计和文档更新不得只看 `HEAD`，也不得覆盖用户已有修改。
- **约束**：数据正确性优先于吞吐量、兼容性和表面完整度。
- **约束**：脚本能力最大，平台主线最小；站点特化逻辑属于脚本，平台只保留通用治理与必要事实。
- **约束**：跨边界返回最小、可验证的结果，不扩张通用 payload 或兼容返回面。
- **约束**：不做页面正文去重，不增加 `content_signature`、SimHash 或 duplicate reward；artifact 字节复用仍使用 `(size, hash)`，两者不是同一概念。
- **约束**：证据不足时允许整组数据不落库，但禁止生成错误的 capture、artifact 或跨记录引用。
- **约束 / 已落地**：GET frontier 保持 id-watermark sweep；按 `get_urls.id` 扫描并以完成水位恢复，不改成持久优先队列。

## 产品和部署边界

- **约束**：本机 Python + PostgreSQL 是推荐运行形态；Docker / Compose 不是运行前提。
- **约束**：不提供 WARC / WACZ 导出，也不把它们保留为待启用功能。
- **约束**：不添加 GitHub Actions；测试和发布门通过本机命令执行。
- **约束**：不兼容旧数据模型、旧路由流或旧 Python facade；需要时可以删除过往数据并重新迁移。
- **约束 / 未落地**：Site-AI fetch 默认零内容持久化。平台不得隐式创建 domain/URL、capture、request body、Artifact、record 或内容到 package 的 provenance；只有脚本显式调用对应写入 API 才产生 durable effect。
- **约束 / 未落地**：`site_ai_record_views` 彻底删除且不增加统一 record/index/locator 替代表。脚本可以自建表、显式保存 archive capture/Artifact，或什么都不保存；平台不规定内容表示和保留周期。
- **已推迟**：trial URL 数量配额不是当前实现要求。历史 `blocked_trial_quota` / `trial_quota_exhausted` 名称不表示真实计数门；未来重启需重新评审。

## Frontier 与主题学习

- **已落地**：GET 与 POST 分表；`get_urls` 承载 sweep 事实，`post_urls` 只登记 fire-once 端点。
- **约束 / 已落地**：sweep 按发现顺序扫描，`topic_score` 只参与发现准入，不改变 sweep 排序。
- **约束 / 已落地**：G2 主题相关性只使用结构型页面文本和有限 DOM 结构；`head/script/style/noscript/template` 及其后代不贡献页面文本。
- **约束 / 已落地**：解析器不检查 CSS、`hidden`、`aria-hidden` 或 computed style，带这些属性的 `<a>` 与其他 `<a>` 行为相同。URL、host、path、query、document title 和 aria 属性值不进入特征。
- **约束 / 已落地**：平台 transport 按规范 apex hostname 共用 PostgreSQL fixed-window 全局额度；数据库时钟、per-apex advisory transaction lock 和原子全窗口 reserve 是权威判断，故障不确定时 fail closed。运维默认是不可放宽的底线，脚本只能加严或加窗口。

## 脚本、存储与 Site-AI

- **约束 / 未落地**：`site_ai_packages` 是唯一 package 注册表，一包一行且可被多个 apex 复用；`apex_domains.site_ai_package_id` 指向包。删除 `crawler_scripts`，不增加 package/file/script 同义表，package 不反向保存 apex 身份。
- **约束 / 未落地**：package ID 决定固定目录，平台不保存逐文件 `script_path`、审核状态或 trial；包内所有文件只接受一次 package 级审核。
- **约束 / 未落地**：`site_ai_packages` 不保存 `package_kind`、`predecessor_package_id`、`content_sha256`、版本链、apex 生产计数和五个现有 JSON 大字段，只保留最小生命周期状态、聚合 trial 成功计数、紧凑状态原因和必要时间。
- **约束 / 未落地**：删除 `script_trials` 与 `site_ai_trial_runs`。trial 成功只原子增加 package 计数；可归因于包的失败设置状态和原因；每次 trial 不永久保存 capture、Artifact、record 或事件行。
- **约束 / 未落地**：LLM 可以用严格 `action=refuse` 拒绝生成；拒绝是 job 结果，不得创建没有可执行代码的 `site_ai_packages` 行。
- **约束 / 已落地**：LLM live exploration 只是自主调用的 MCP 工具，不是 generation 主线步骤；direct/proxy pool 与 HTTP/browser 都可选择，工具不另设次数预算或本地 pacing，实际发送仍消费全局 apex 额度。
- **约束**：Site-AI 不使用站点级 `mission`；主题词作为结构化代码数据传入，所有站点共用通用 prompt，代理地址不向模型暴露。
- **约束**：Luna、xhigh、Pixiv、具体代理配置和评测归档层级只属于当次评测参数，不是持续产品约束。

## 主动计划

- **约束**：被动入口（URL -> apex 当前 package）与主动入口（scheduler -> apex plan -> 当前 package）并存；同一 package 可服务多个 apex，计划和运行失败仍按 apex 隔离。
- **约束 / 未落地**：持久化控制反转到脚本和显式平台原语。主动 gateway 已具备零副作用 fetch，但普通 Site-AI routed fetch 尚未满足整体目标；平台不得保留固定的 fetch/save/discover 主线，也不解析任意返回 dict 来猜测持久事实。
- **约束**：普通 Site-AI fetch 正常返回且内存验证通过即可成功；只有脚本显式选择 durable archive capture 时才要求 runtime typed persistence proof。
- **约束 / 已落地**：主动 gateway fetch 不自动创建 `get_urls`、capture 或 Artifact；该零副作用语义必须扩展为普通 Site-AI fetch 的默认行为，脚本可以显式 `submit_url`、保存 archive capture/Artifact 或写自定义表。
- **约束 / 已落地**：平台 `fetch_http` / `fetch_playwright` 自动限速；脚本可把更严窗口直接传给 fetch。直接使用其他网络库不会获得平台预算或限速保证，只有脚本显式 `reserve_rate_limit` 才会消费共享额度。
- **约束 / 已落地**：`crawl_plans` 保存调度事实；scheduler 按 plan id 轮转到有界 ready pool，以切片预算和自动续跑控制执行。
- **约束**：站点逻辑断言使用普通 Python 代码；平台不新增通用逻辑断言 DSL，断言失败本身也不自动冻结 apex。
- **约束**：容量设计面向约 10^5 到 10^6 个域名计划，但当前端到端吞吐尚未证明，不能把规模目标写成已验证能力。
- **约束 / 已落地**：不恢复 `crawl_plans(status, next_run_at)` due-time 索引；接受最早闹钟查询的读放大，也不承诺 plan 调度延迟 SLA。

## 维护规则

- 新的明确决定应先写入 `docs/requirements-and-framework.md`，必要时在此登记摘要。
- 已失效决定直接从本文删除；原因和过程由 Git 历史或研究索引保存，不在现行正文中叠加取代注。
- 代码尚未满足的决定必须标记为实现债务，不能按当前实现把需求改成“已完成”。
