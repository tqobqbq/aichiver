# Runtime Capability 与 Browser Escalation MVP

日期：2026-05-16

## 目标

为脚本和未来 AI spec 提供一个小而明确的 capability policy 核心，先解决能力命名、runtime mode 校验和浏览器升级决策的审计输出。

## 已实现范围

- 新增 `src/webarchiver/runtime_capabilities.py`。
- 定义 runtime capability：
  - `requests_fetch`
  - `browser_navigate`
  - `browser_click`
  - `browser_wait`
  - `browser_scroll`
  - `extract_structured`
  - `collect_links`
  - `emit_capture`
  - `emit_discovered_url`
- 定义 runtime mode：
  - `requests_only`
  - `selective_render`
  - `browser_first`
- `evaluate_runtime_capability_policy()` 返回审计友好的 `RuntimeCapabilityDecision`。
- `decide_browser_escalation()` 根据请求结果和页面信号建议 `selective_render` 或 `browser_first`。
- 新增单元测试 `tests/unit/test_runtime_capabilities.py`，按 TDD 先观察缺失模块失败，再实现最小通过代码。
- Generated-script `capability_policy` 现在额外暴露 runtime 映射和 policy decision evidence：
  - `runtime_policy_version`
  - `runtime_capabilities`
  - `runtime_capability_mapping`
  - `runtime_capability_decision`
  - `non_runtime_capabilities`
- Generated workflow 现在把 generation 内的 runtime capability decision 汇总为 run-level `runtime_capability_evidence`，并写入 generated run evidence，方便审查一次运行实际请求/阻断/建议的能力集合。

## 策略决策

- `requests_only` 只允许 requests 抓取、结构化抽取、链接收集和 emit 能力；浏览器动作会被阻断，并建议升级到 `selective_render`。
- `selective_render` 允许受控浏览器导航、等待、点击、滚动和 requests 能力；它代表按需渲染，不代表默认浏览器优先。
- `browser_first` 必须显式传入 `reviewed_browser_first=True`，否则阻断；后续应由治理链路提供该 grant。
- 升级决策只返回 decision/reason，不直接调用 Playwright、不写数据库、不修改 frontier。
- 用户已确认旧 `generated_policy.py` 能力名后续要迁移/映射到新 runtime capability 词表；当前先提供兼容映射入口，避免破坏当前 AI 生成脚本测试和 prompt 契约。
- `normalize_legacy_generated_capabilities()` 已把 `http_get`、`html_parse`、`link_discovery`、`structured_extraction` 等旧名映射到新 runtime capability。
- Generated policy 的 runtime 接入只做 additive enrichment；旧 `requested_capabilities`、`status`、`checks`、模板 metadata 结构保持兼容。
- 用户已确认 `schema_declaration` 不算 runtime action；它保留在 generated policy metadata 中，并通过 `non_runtime_capabilities` / `runtime_capability_mapping.runtime_capability = null` 进入审计 evidence。

## 未决问题

- `reviewed_browser_first` 的正式来源：route package review、generated workflow release，或独立 capability review event。
- `browser_click` 是否需要拆成只读交互、翻页交互和会改变远端状态的交互。
- escalation signals 的生产者应如何标准化：requests capture、page classifier、trial benchmark 或 capture manifest。

## 下一步

- Route package trial/runtime 侧还需要接入同一 run-level evidence contract。
- AI spec v1 的 capability policy 字段继续复用 `runtime_capabilities.py`，避免复制 capability 字符串表。
- 为 requests capture 和 page classifier 产出 `empty_response`、`js_required_marker`、`rendered_content_required` 等标准 signal。
