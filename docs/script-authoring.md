# 脚本编写指南

## 目的

本文说明当前 WebArchiver 架构下如何编写 crawler script 或 route package 内脚本。

系统的主方向仍然是脚本优先：

- 主程序负责选择执行单元
- 脚本负责抓取、持久化、发现和渲染
- 主程序只接受受控输出
- 正式 capture 回放统一走 `render_capture(capture_kind, capture_id)`；`render_view(capture_id)` 仅保留为 GET 兼容 hook

trial route package 在信任边界上是例外：worker 会在受限 trial 数据库上下文中执行 trial router 和 capture 脚本，主程序只接收 trial evidence。

## 最小 hook 契约

当前文档契约要求脚本至少暴露：

- `simulate_schema(script_id)`
- `apply_schema(script_id)`
- `capture_url(script_id, url, **kwargs)`
- `analyze_html(script_id, capture_kind, capture_id)`
- `render_capture(capture_kind, capture_id)`

`render_view(capture_id)` 不是新契约的必需 hook，只作为旧 GET 脚本的兼容入口。

当前运行时仍然主要依赖 hook 名称约定，因此新增 hook 时必须同步修改文档、模板、helper 和测试。

`load_script_module()` 会在导入后附加 `__webarchiver_contract_report__`，`webarchiver script-doctor <script.py>` 会直接输出同一份契约报告。报告按 `schema`、`capture`、`render`、`discovery`、`router` 分组列出入口点，并包含 capabilities、DDL intent、render hook 和缺失必需 hook。普通 crawler script 必须满足上述 schema、capture 与 kind-aware render hook；route package 的 `router.py` 只要求 `route_url(url)`。新生成的编号脚本必须在模块级绑定 `capture_url` 和 `render_capture`，并继承 `SiteScript`。

## 轻量 route package manifest

受治理 route package 目录必须包含轻量 `manifest.json`。它只描述 package 元数据和最小入口，不承载完整 route rule、frontier policy 或 extraction 规则。

默认结构为：

```json
{
  "manifest_version": 1,
  "package_kind": "route_package",
  "apex_domain_id": 7,
  "script_id": 10,
  "entrypoints": {
    "router": "router.py"
  },
  "capabilities": ["route_url"]
}
```

review 阶段会校验：

- `manifest_version` 必须为 `1`
- `package_kind` 必须为 `route_package`
- `script_id` 必须与 route package 记录一致
- `entrypoints.router` 必须为 `router.py`
- `capabilities` 必须包含 `route_url`

`router.py` 仍需导出可调用的 `route_url(url)`。轻量 manifest 的目的只是让包元数据可审计、可 diff，并避免继续完全依赖隐式文件约定。

### `analyze_html` hook

`analyze_html` 用于对已抓取页面进行批量分析（例如识别列表页与详情页的关系、提取重复模板特征、评估页面价值）。它是契约必需 hook，脚本作者应实现；但注意**平台侧的批量触发（"爬取到大量同域名 URL 时调用"）目前未实现**，当前没有运行时调用方（远期目标，见 `docs/open-questions.md`）。

### Extraction Schema Contract

`src/webarchiver/extract/schemas.py` 提供 `ExtractionField` 和 `ExtractionSchema`，用于描述脚本希望稳定产出的结构化字段。`ScriptContract` 可以携带 `extraction_schema`；验证 runtime 会使用 schema 的 `key_fields`，或在未设置 key fields 时使用 required fields，计算样本输出的 fill rate。

当前这是 typed contract primitive，不是完整抽取 DSL。字段名必须唯一，`key_fields` 必须指向 schema 中已定义的字段。

AI-generated script plans can include the same `extraction_schema` contract. The provider validates and normalizes it before writing the generated script, and the template exposes it as an `extraction_schema` class attribute for review and benchmark scoring evidence.

When generated-script samples include stored HTML or text, the platform adds deterministic `site_structure` evidence before calling the LLM. This evidence summarizes DOM shape, repeated class/id blocks, pagination links, forms, auth-wall signals, and heading/time content hints. Script authors should treat it as review evidence and a starting point for selectors or extraction schemas, not as a complete extraction DSL.

页面结构契约不再以 selector 清单表达：生成脚本的结构断言与抽取由同号 `N.codec.html` 承载（字面锚点 + 洞），drift 证据全量落在 trial evidence（`drift_evidence` + 超限 sidecar）。修复漂移时优先基于 drift 证据离线重写 codec，而不是在 Python 里维护 selector 备选族。（历史的 GeneratedSpec `selector_artifacts` 机制已随 CLI-agent 重构删除。）

## DDL 规则

脚本默认没有立即执行正式 DDL 的权限。

目标行为：

- `simulate_schema()` 在 trial 期间总能工作
- `apply_schema()` 必须检查 gate 状态
- 真实 DDL 只在满足以下条件后开放：
  - 至少 10 次成功且自验证通过的 trial
  - 存在人工审核元数据
- route package trial 写入必须留在隔离 trial schema；正式 DDL 继续通过 `apply_schema()` 和治理 API 执行

应优先使用平台提供的受控 helper，而不是自行拼装 DDL gate 逻辑。

## `ScriptContext`

编写新脚本时，优先通过 `ScriptContext` 获取平台能力，而不是手工拼装 helper。

`ScriptContext` 当前提供的核心能力包括：

- script metadata（`get_script`）
- trial recording（`record_trial`）
- DDL gate 状态（`can_enable_real_ddl`）
- trial summary（`trial_summary`）
- codebook 访问（`scheme_code`、`content_type_code`）
- domain / URL upsert（`get_or_create_apex_domain`、`get_or_create_full_domain`、`get_or_create_url`）
- URL 发现写入（`ingest_discovered_url`）
- artifact 持久化（`store_artifact`）

注意：`ScriptContext` 的 domain/URL/artifact 方法底层调用 `src/webarchiver/storage/shared.py`。

## Trial 与 Trusted 的能力边界

Trial package code may run real capture logic before review，但应理解它与 trusted package 的边界不同。

启用 trial DB role isolation 后：

- 新 `SessionLocal()` 会继承 trial schema binding
- trial search path 不会回退到 `public`
- 平台 SQLAlchemy 路径会阻止显式 `public.*` 写入
- 通过项目 helper 与 `SessionLocal()` 产生的写入将落到指定 trial schema

Reviewed and promoted packages 会走正常 trusted execution path，而不再处于 trial DB role isolation 约束下。

必须同时记住：

- restricted PostgreSQL role 只提供数据库写隔离
- network egress is not restricted by this mode
- 它不是完整 hostile-code sandbox

## 基线模式

### GET 基线脚本

适用于：

- 通过普通 GET 拉取页面
- 原始响应是主要 artifact
- 希望把 HTML 中 `href` 和 `src` 视为发现 URL

### POST 基线脚本

适用于：

- 请求体本身有保存价值并参与 URL 身份
- 请求体 artifact 与规范化 Content-Type 组成 `RequestBody`
- URL 与 `PostCapture` 引用同一 `request_body_id`
- 响应体进入独立 `artifacts`

### 示例脚本

`example_com.py` 是一个可参考的域特定 GET 脚本，沿用了基线继承方式。

### SiteScript 默认抓取与反爬 hook

AI / route package 里的编号脚本默认继承 `scripts.system.site_script_base.SiteScript`。这个基类先把 GET/POST 归一化为 `ScriptRequestSpec`，再由 `request_transport(request_spec)` 执行平台受网络策略保护的 HTTP 请求；模板不携带 transport module 参数。确需特殊传输的手写脚本只能覆盖这一 typed hook，并对完整 spec 明确支持或拒绝，不能定义 URL-only transport。默认 `fetch()` 走平台 `CaptureOrchestrator`，先 requests，再按检测结果进入 browser、Cloudflare/captcha 外部 solver、login 或 proxy tier；升级链路无法通过时以 `blocked` 结果收尾（没有人工 handoff tier）。需要定制时可覆盖 provider seam——`capture_settings()`、`capture_orchestrator()`、`capture_providers()`、`capture_postprocessors()`（`scripts/system/site_script_base.py`）。被动限速也属于脚本扩展点：`rate_limit_windows=None` 使用运维默认，显式 tuple 完整替换默认（可以加严或放宽），`()` 表示该 routed script 不限速；需要按 URL 决策时可覆盖 `reserve_rate_limit(apex_id, *, url, cost)`，直接返回 `True` 放行而不消费 LRU。

主动计划和自由函数脚本可使用 `webarchiver.script_api.network_gateway()`，或直接调用 `fetch_http` / `fetch_playwright`。`fetch_http` 固定走普通 HTTP GET/POST，`fetch_playwright` 固定走 Playwright 浏览器 GET；两者返回同一种 `FetchResponse`：`body` 始终是原始 `bytes`，另有 `status_code`、`content_type` 和规范化的 `cookies`，不公开完整响应 headers。它们自动计入主动计划的切片预算，但**不自动限速**；需要礼貌限速时，脚本先显式调用 `reserve_rate_limit(url, windows=..., cost=...)`，消费该 plan 子进程内共享的 apex fixed-window LRU。policy 是一组 AND 关系的 `(duration_seconds, capacity)` windows；一次 reserve 的正整数 cost 会在允许后原子加入所有窗口。未显式给 cost 时，主动 API 按发送前 URL 分类：document/HTML 或无法判断的类型 cost=10，明确非 HTML 静态资源、数据或压缩包 cost=1；显式正整数可覆盖分类。若 cost 大于任一窗口 capacity，则该请求永远无法准入，API 会立即抛 `ValueError`，不会返回零等待重试。它们也不建 `get_urls`、capture 或 artifact 行。文本和 JSON 由脚本按站点实际编码自行解码。需要保存时显式调用 `store_artifact`/表 API，需要完整平台捕获时显式调用 `capture_routed_url`，需要被动复扫时显式调用 `submit_url`。长 CPU/DB 循环应只在游标或批次真正推进后调用 `plan_progress()`，供无进展 watchdog 判断。脚本也可直接使用其他网络库；这类请求既不自动计入 gateway 预算，也不自动限速，除非脚本在发送前同样显式 reserve。当前自定义表使用数据库全局表名；schema 相同时可由多个域名共享并用域名/计划键区分，平台不做自动隔离。

## 脚本模板

当前模板生成入口在：

- `src/webarchiver/script_runtime/templates.py`

模板应优先体现：

- 继承基线脚本基类
- 继承平台 typed request transport
- 导出标准 hook

## 渲染规则

`render_capture(capture_kind, capture_id)` 必须：

- 只依赖存储数据
- 不抓取线上实时网页
- 尽可能还原原页面
- 在需要时清楚标记 session reuse 上下文

## Artifact 规则

### GET capture

- 一个 `get_capture`
- 一个 `get_artifact`

### POST capture

- 一个规范化 `request_body`（请求 artifact + 请求 Content-Type）
- 一个引用同一 `request_body_id` 的 `post_capture`
- 一个响应 artifact

artifact 复用键为 `(size, hash)`。

## 基线 URL 发现规则

当前基线脚本把 HTML URL 发现拆成三层：

- `extract_url_candidates(context)`：从 HTML 提取瞬时 `UrlCandidate`，保留锚文本、周边文本、DOM 区域、`rel`、来源属性和 selector；不写数据库。
- `evaluate_url_candidate(candidate, context)`：对单个候选做 URL 安全过滤、主题/结构规则评分和在线模型评分；`context` 同时提供原始 HTML 与惰性解析的 DOM，供站点脚本按页面结构细化判断。
- `discover_urls(...)`：固定编排抽取与逐条评估，并在评估后按 canonical URL 保留结构/评分证据最强的一次出现，再负责整页概率/配额准入、domain gate、批量写入和 fast-feedback。涉及全候选集合的逻辑不应塞进单 URL hook。

默认抽取 HTML 中的：

- `href`
- `src`

子类最常覆盖 `evaluate_url_candidate`，调用 `super()` 后依据
`candidate.dom_region`、`anchor_text`、`surrounding_text` 或
`context.document` 增减分或拒绝；站点使用非标准链接标记时再覆盖
`extract_url_candidates`。`receive_url` 是目标 routed script 对外部提交 URL
的所有权/范围判断，没有来源 HTML，因此不能替代这里的候选判断。

## AI 生成脚本建议

AI 生成走 CLI agent loop（`site_ai/agent_generation.py`，唯一后端）：agent 在仓库外租约草稿目录中**直接编写**编号 `N.py`（SiteScript 子类）、同号 `N.codec.html` 与 `router.py`；程序侧以 AST 契约检查（`_validate_site_script_contract`）+ codec round-trip 校验把关，然后照常进入 script/trial 治理流程（trial schema 隔离、10 次试跑 DDL 门、人工审批晋升）。历史的 "profile → 受限 plan → 平台模板写入" 分阶段 provider 流程已删除。

generated-script trial evaluation calls the platform worker capture boundary for each trial URL. This keeps generated capture execution on the same timeout-managed worker path as other script capture work, instead of loading generated capture code directly in the workflow process.

生成脚本时优先遵守：

- 优先使用 `ScriptContext`
- 能复用基线继承就不要自造完全新模式
- render 逻辑保持紧凑
- 明确 capture kind 语义
- 输出清晰 trial validation 结果

避免：

- 直接绕开治理写 unconstrained DDL
- 在 render 中访问线上网络
- 随意发明新的持久化规则
