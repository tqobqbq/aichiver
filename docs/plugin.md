# Browser Extension: Current Reality and Future Plan

## 当前现实（2026-07）

浏览器扩展已整体删除。它此前唯一承担的 human handoff 通道（operator 轮询 `/api/handoff/next`、人工解挑战后回传 cookies）随 POST fire-once 重构一并移除（`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` §5）：`extension/` 目录、`api/routes_human_handoff.py` 与 `human_handoff_token` 设置均不复存在。

当前插件面只是一个空占位。代码状态端点是权威事实源，`api/routes_plugin.py` 明确报告：

- `stable_capabilities: []`
- `experimental_capabilities: []`
- `browser_ingest_supported: false`
- `offline_queue_supported: false`

数据库中没有 browser session / navigation-event 表，也没有 capture-ingest 或 session-import 端点。

安全边界见 `docs/security.md`（会话复用模型一节区分了已实现与远期部分）。

---

## 远期方案（未实现，非一期承诺）

以下为保留的产品方向，实现前不应被文档或集成方当作现有能力；若重启浏览器扩展，也将从零开始实现（无可复用的 handoff 扩展代码）。

### Single-page capture（远期）

扩展收集 URL、title、页面 HTML/DOM capture、可见链接、可选截图元数据,payload 发送到后端并由 routed crawler script 处理。

### Time-window capture（远期）

扩展记录 navigation events、active tab URL 变化、周期性 DOM capture、时间戳与会话标识;后端存入 browser session 表,并可把重要页面晋升为常规脚本 capture。

### Offline buffering（远期）

浏览器暂时离线时本地排队未发送事件,重连后按序重放,并标记上传状态避免重复。

### Session import（远期）

认证抓取的会话材料导入通道:

- 只采集最小必要浏览器状态
- operator 显式控制允许的域名/子域名（白名单）
- 加密上传会话材料
- 支持吊销与过期

安全边界:allowlist 外禁止会话复用;导入与复用全程审计;敏感数据与普通抓取状态分离。

### 目标浏览器（远期）

v1 优先 Chromium 系（Chrome、Edge 及其他兼容浏览器）。
