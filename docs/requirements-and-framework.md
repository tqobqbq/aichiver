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

- 以 PostgreSQL 保存核心事实和脚本选择的结构化/文本记录，以 Artifact/object storage 保存平台 capture 响应和脚本显式选择的对象。
- 支持 requests/httpx 风格采集、Playwright 采集和脚本显式发起的 POST。
- 通过可恢复的 GET frontier 持续发现和重访高价值 URL。
- 让脚本或受治理 route package 承载站点特化的抓取、持久化、发现和渲染逻辑。
- 让 Site-AI 基于已保存证据生成站点脚本、codec 和 router，并经过 trial、验证和人工审核后晋升。
- 通过只依赖持久数据的路径回放 capture。

浏览器扩展已经删除，不是当前运行面或一期承诺。若未来重新提出扩展采集，必须作为新需求评审，不能从历史代码或文档推导。

## 全局硬约束

- 数据正确性优先于吞吐量、兼容性和表面完整度。
- 脚本能力最大，平台主线最小：站点特化行为属于脚本，平台只保留身份、调度、治理、隔离和必要事实。
- 跨边界只返回最小、可验证的结果，不扩张通用 payload 或兼容返回面。
- 证据不足时允许整组数据不落库；禁止生成错误的 capture、artifact 或跨记录引用。
- 不追求旧数据模型、旧路由流或旧 Python facade 兼容；必要时可以删除过往数据并按当前 schema 重建。
- 不提供 WARC/WACZ，也不把它们保留为可启用或待实现能力。
- 不添加 GitHub Actions workflow；测试和发布门通过本机命令运行。

## Capture、Payload 与回放

- 被动 routed capture 由平台事务性保存一份 source-response Artifact，并把 capture、来源 URL、抓取时间和 Artifact provenance 结算为同一组可信事实。
- 平台不得再为 Site-AI record 自动派生所谓 useful-payload 或 batch Artifact。source-response Artifact 之外的持久化是脚本接口能力，由生成代码按站点需求显式选择。
- Site-AI 可以把完整 record 写入 `site_ai_record_views.record_json`，也可以在受治理自定义表的 JSON、JSONB 或 TEXT 列保存完整结构化结果、正文或 raw HTML；这些内容不因大小或语义被强制改写成 Artifact 引用。
- `store_artifact` 仍是显式工具，适合脚本决定独立保存的二进制、媒体、响应或其他对象；不得把 batch Artifact/indirection 设为所有记录的必经层。
- 生成脚本应根据站点内容、查询和回放需求选择高效表示并保存完整有效数据；平台只实施类型、SQL 安全、trial 隔离、事务和引用完整性约束，不替 LLM 制定统一内容语义。
- Artifact 只按 `(size_bytes, content_hash)` 复用完全相同的字节。这不是页面内容去重。
- 不实现页面正文去重、`content_signature`、SimHash、duplicate reward 或相似页面唯一索引。
- 公开浏览器回放身份必须是 `/render/{unix_seconds}/{original_url:path}`，不暴露 capture ID。APP origin 只返回受控 wrapper，REPLAY origin 只返回 payload，两者必须是不同 origin。
- `render_capture(capture_kind, capture_id)` 是脚本/CLI 的内部精确诊断 hook；`render_view(capture_id)` 只作为旧 GET 脚本兼容 hook，都不得作为公开 Web 身份。
- 渲染只能读取已保存 capture/artifact，不得访问线上网络；匹配失败必须在本站失败，不得回源。Timemap/Timegate 只包含 GET，POST 只在归档页面发起相同 URL、规范 Content-Type 和请求字节时回放。

## 域名、URL 与请求身份

- 域名模型保留 `apex_domains` 和 `full_domains`；`full_domains` 指向 apex，apex 自身的 `subdomain` 为 `NULL`。
- GET 与 POST 分表。`get_urls` 是 GET frontier 唯一持久化对象；`post_urls` 是无调度语义的 fire-once 端点注册表。
- `get_urls` 身份为 `(full_domain_id, scheme_code, path)`。
- `post_urls` 身份为 `(full_domain_id, scheme_code, path, request_content_type_code)`。
- `path` 包含 query、不含 fragment；HTTP method 由表名承载。
- POST 请求 body 不参与 URL 身份。请求字节保存为 Artifact，并与规范化 Content-Type 组成 `RequestBody`；每条 `post_captures.request_body_id` 引用实际发送的请求体，响应使用独立 Artifact。
- POST 只能由脚本显式发起，平台不得将其加入 GET frontier 或自动重试。

## Frontier 与主题学习

- GET 调度保持 id-watermark sweep：按 `get_urls.id` 升序扫描，以持久完成水位恢复，不改成持久优先队列。
- `topic_score` 和在线模型只控制发现阶段的准入；已准入 URL 不按主题分重排。
- fast-feedback lane 可以在普通 FIFO 前执行，但仍受同一准入、安全和限速门约束，且不改变持久 sweep 身份。
- `get_urls` 保存 URL 身份、评分、抑制、seen/attempt/success 时间和最近抓取摘要；不增加持久执行状态机或 claim lease。
- 失败也是本轮完成；本轮不重试，下轮按 sweep 语义自然重访。
- FTRL 特征只来自结构型页面文本和有限 DOM 结构：`head/script/style/noscript/template` 及其后代不贡献文本；不检查 `hidden`、`aria-hidden`、CSS 或 computed style，带这些属性的 `<a>` 按普通 `<a>` 处理。URL、host、path、query、document title 和 aria 属性值不进入模型。
- 平台 transport 必须按规范 apex hostname 共用 PostgreSQL 全局 fixed-window 额度：数据库时钟定义过期，per-apex advisory transaction lock 串行判断，拒绝零 counter 写入，允许时原子 upsert 全部 AND window；不确定故障 fail closed。平台默认 policy 不可放宽，脚本只能加严或添加窗口。直接第三方网络不在平台保证范围内。

## 脚本、Route Package 与 DDL

- apex 的 `route_script_id` 选择数值 route package；`script_id=0` 是合法、可修改的默认包，不回退到旧 router map 或 requests baseline 路由流。
- 脚本负责站点抓取、持久化、发现和渲染；平台负责选择执行单元、提供受控上下文并记录治理证据。
- 新 package 先进入 staging/trial；trial 可以执行真实抓取，但正式状态和 trial 写入必须隔离。
- trial URL 数量配额已明确推迟，不是当前实现要求；`blocked_trial_quota` / `trial_quota_exhausted` 只保留为历史结果名，不得声称存在真实计数门。未来若重启该需求需重新评审计数和并发语义。
- trial 成功只形成审查证据，不直接等同于正式归档成功。
- 脚本默认从 DDL simulate 开始；真实 DDL 至少要求 10 次成功且自验证通过的 trial、人工审核元数据和显式生产开关。
- 受控 DDL 和自定义表操作必须通过平台 helper；脚本不得绕过 gate 拼接任意正式 DDL。
- restricted PostgreSQL role 与 trial schema 只构成数据库/进程隔离，不得描述成完整 hostile-code sandbox 或网络出站隔离。

## Site-AI 生成约束

- 生成后端是 CLI agent loop；agent 在仓库外的 run-scoped draft 中直接编写同号 `N.py`、`N.codec.html` 和 `router.py`，通过确定性校验后再物化。
- `N.py` 与同号 codec 都必须进入受治理 package 并记录在 Git；编号工件及其绑定保持 append-only，router/manifest 只作为可变指针层；跨字段相等必须分别保存并由断言验证。
- codec 漂移处理必须 fail closed；运行时不使用 LLM 仲裁，LLM 只参与离线生成、审查或修复。
- 多形态页面使用确定性的统一 one-of/关系契约；平台的 induce/derive 代码不得替 LLM 提出价值判断。
- LLM 可以拒绝生成站点脚本。拒绝必须是显式、可审查的终态，不能用占位或低质量 package 代替。
- 现场探索只作为 LLM 自主选择的 MCP 工具，不是生成主线固定步骤；工具不设置抓取次数预算或本地 pacing，真实发送仍受平台全局 apex policy 约束。
- Site-AI 不使用站点级 `mission`。主题词以结构化代码数据传入，所有站点共用通用 prompt，代理地址和凭据不向模型暴露。
- Luna、xhigh、Pixiv、具体代理设置和评测归档层级只属于当次评测参数，不是持续产品约束。

## 实现与维护入口

- 当前 as-built 架构：`docs/architecture.md`
- 持久化边界：`docs/persistence-principles.md`
- 目录归属：`docs/repository-structure.md`
- 当前明确决定：`docs/review-decisions.md`
- 实现差距：`docs/current-state-and-architecture-debt.md`
- 未决与已接受未实现事项：`docs/open-questions.md`
- mounted API：`docs/api-route-inventory.md`

新需求先更新本文；实现完成后再同步架构、差距、领域文档和验证测试。不要在历史日志中建立新的规范入口。
