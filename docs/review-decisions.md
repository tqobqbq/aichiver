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
- **约束 / 已落地**：被动 routed capture 保存一份平台 source-response Artifact 与 provenance；平台不自动创建 derived useful 或 batch Artifact。
- **约束 / 已落地**：Site-AI 生成代码自主选择附加持久化。完整 `record_json`、自定义表 JSON/JSONB/TEXT、正文、raw HTML 和显式 `store_artifact` 都允许；平台不按内容语义或大小强制 Artifact 中转。
- **已推迟**：trial URL 数量配额不是当前实现要求。历史 `blocked_trial_quota` / `trial_quota_exhausted` 名称不表示真实计数门；未来重启需重新评审。

## Frontier 与主题学习

- **已落地**：GET 与 POST 分表；`get_urls` 承载 sweep 事实，`post_urls` 只登记 fire-once 端点。
- **约束 / 已落地**：sweep 按发现顺序扫描，`topic_score` 只参与发现准入，不改变 sweep 排序。
- **约束 / 已落地**：G2 主题相关性只使用结构型页面文本和有限 DOM 结构；`head/script/style/noscript/template` 及其后代不贡献页面文本。
- **约束 / 已落地**：解析器不检查 CSS、`hidden`、`aria-hidden` 或 computed style，带这些属性的 `<a>` 与其他 `<a>` 行为相同。URL、host、path、query、document title 和 aria 属性值不进入特征。
- **约束 / 已落地**：平台 transport 按规范 apex hostname 共用 PostgreSQL fixed-window 全局额度；数据库时钟、per-apex advisory transaction lock 和原子全窗口 reserve 是权威判断，故障不确定时 fail closed。运维默认是不可放宽的底线，脚本只能加严或加窗口。

## 脚本、存储与 Site-AI

- **约束 / 已落地**：数值 route package 是唯一当前路由模型；`script_id=0` 是合法、可修改的默认包，不回退到旧 router 或 requests baseline 路由流。
- **约束 / 已落地**：平台只固定结算被动 capture 的 source-response Artifact 和可信 provenance；额外 Artifact/custom-table/record 存储是提供给生成代码的接口，不属于平台固定主线。
- **约束 / 已落地**：Site-AI 可按站点需要永久保存 raw HTML、完整正文或完整结构化结果；不要求生成 batch Artifact 或统一 payload indirection。生成脚本仍须保存其 record contract 声明的完整有效数据。
- **约束 / 已落地**：LLM 可以用严格 `action=refuse` 拒绝生成站点脚本；拒绝不携带 payload/Artifact、不注册脚本，只保存 review-only 审查事实。首次生成保留默认 route，rewrite 保留 frozen predecessor 与 paused apex，不伪造低质量 package。
- **约束 / 已落地**：LLM live exploration 只是自主调用的 MCP 工具，不是 generation 主线步骤；direct/proxy pool 与 HTTP/browser 都可选择，工具不另设次数预算或本地 pacing，实际发送仍消费全局 apex 额度。
- **约束**：Site-AI 不使用站点级 `mission`；主题词作为结构化代码数据传入，所有站点共用通用 prompt，代理地址不向模型暴露。
- **约束**：Luna、xhigh、Pixiv、具体代理配置和评测归档层级只属于当次评测参数，不是持续产品约束。

## 主动计划

- **约束 / 已落地**：被动入口（URL -> router -> 编号脚本）与主动入口（scheduler -> package plan）并存；主动计划不依赖主 URL 表或发现边。
- **约束 / 已落地**：持久化控制反转到脚本和平台原语。平台不恢复固定的通用 fetch/save/discover 流程，也不解析任意脚本返回 dict 来猜测持久事实。
- **约束 / 已落地**：主动 plan 正常返回即本次切片成功，抛异常即失败；被动 capture 身份只接受 runtime 的 typed proof。
- **约束 / 已落地**：主动 fetch 首选可计切片预算的 gateway，但不自动创建 `get_urls`、capture 或 artifact；脚本可以显式 routed capture、`submit_url` 或保存 Artifact。
- **约束 / 已落地**：平台 `fetch_http` / `fetch_playwright` 自动限速；脚本可把更严窗口直接传给 fetch。直接使用其他网络库不会获得平台预算或限速保证，只有脚本显式 `reserve_rate_limit` 才会消费共享额度。
- **约束 / 已落地**：`crawl_plans` 保存调度事实；scheduler 按 plan id 轮转到有界 ready pool，以切片预算和自动续跑控制执行。
- **约束**：站点逻辑断言使用普通 Python 代码；平台不新增通用逻辑断言 DSL，断言失败本身也不自动冻结 apex。
- **约束**：容量设计面向约 10^5 到 10^6 个域名计划，但当前端到端吞吐尚未证明，不能把规模目标写成已验证能力。
- **约束 / 已落地**：不恢复 `crawl_plans(status, next_run_at)` due-time 索引；接受最早闹钟查询的读放大，也不承诺 plan 调度延迟 SLA。

## 维护规则

- 新的明确决定应先写入 `docs/requirements-and-framework.md`，必要时在此登记摘要。
- 已失效决定直接从本文删除；原因和过程由 Git 历史或研究索引保存，不在现行正文中叠加取代注。
- 代码尚未满足的决定必须标记为实现债务，不能按当前实现把需求改成“已完成”。
