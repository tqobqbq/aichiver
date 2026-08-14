# Fetch Escalation 与反爬边界

本文描述当前抓取升级链，不保存已删除 human handoff 的历史设计。真实实现入口是 `src/webarchiver/capture/escalation/orchestrator.py`。

## 当前能力

`CaptureOrchestrator` 以 apex 为状态作用域，按响应证据在受支持 tier 之间升级：

1. 使用 requests transport 发起请求。
2. 检测 login、Cloudflare、captcha 或必须浏览器渲染的信号。
3. 在配置允许时尝试登录、外部 solver、sticky proxy 或 browser tier。
4. 成功则保存更新后的 cookie/session 状态；全部支持路径失败则返回 `challenge` 或 `blocked`。

当前没有人工 handoff tier、`PendingHumanChallenge`、`/api/handoff/*` 或浏览器扩展回写。文档和 UI 不得声称这些能力已实现。

## 会话与凭据

`ApexSession` 保存可复用的 cookies/storage state、sticky proxy、auth state、tier floor 和有界 challenge flags。requests 与 browser tier 使用同一规范化 cookie 语义；更新按 cookie identity 合并。

`ApexCredential` 保存每 apex 的登录入口和加密凭据。`capture/escalation/credentials.py` 使用项目 encryption key 进行静态加密；密钥、明文凭据和完整 session 不得进入模型上下文或普通日志。

当前不提供通用 session import、域名白名单、吊销或过期控制面。

## Proxy Pool

`ProxyEndpoint` 与 `ProxyPool` 提供可选代理池：

- 未启用或无 endpoint 时使用 direct disposition。
- 可用代理按权重选择，并对同 apex 保持 sticky，维持 cookie/session 一致性。
- GET transport 失败可冷却失败代理并尝试另一节点。
- 所有代理都在 cooldown 时返回 deferred；不能把“暂时无可用代理”静默解释为 direct。
- 结果只公开 `proxy_endpoint_id` 等非敏感元数据，不公开代理 URL 或凭据。

代理 endpoint 列表使用短 TTL 进程内缓存；这不是跨进程一致的健康状态或全局限速器。

## Login、Cloudflare 与 Captcha

- login detector 只在明确表单/状态/既有 apex flag 支持时触发；有 credential 时最多执行受限登录流程。
- Cloudflare 和 captcha solver 只有在显式配置、通过 provider 选择且输入完整时使用。
- 交互挑战可以从 requests 升级到 browser；solver/browser 仍失败时保留 challenge kind 并阻塞。
- captcha token 通过受限 browser 页面应用并提交，不形成通用任意脚本注入面。
- 连续成功后可以降低 browser tier floor；状态改变写回 `ApexSession`。

所有 detector 都是启发式信号，不是服务端身份或成功证明。最终成功仍要求 HTTP 结果可接受且不再命中 challenge/login/browser-required 信号。

## POST Fire-Once

POST request spec 必须在 transport 之间保持 method、body、Content-Type 和语义不变，并且只发送一次：

- transport 异常抛 `UnsafePostReplayError`；不换代理、不降级 GET、不自动重试。
- 已返回的 POST 响应如果显示 challenge/browser requirement，保留该响应并返回阻塞结果，不再次发送。
- browser tier 只有显式支持完整 POST `ScriptRequestSpec` 时才能发送；URL-only browser transport 必须 fail closed。
- POST 不进入 frontier；以后是否再次执行由站点脚本的新业务调用决定。

## Site-AI Validation 与限速

`prepare`、`trial` 和 `router.run` 都允许通过平台helper联网；validation不使用隔离trial schema，也不禁止
browser、proxy、login、solver或子进程。package无egress的网络边界见`docs/script-runtime.md`。平台不得把
“validation最终rollback”描述成网络效果可撤销。

通过`ctx.http`、`ctx.browser`或其他平台transport的请求，在每个顶层attempt前按规范apex hostname执行
PostgreSQL全局reserve。一次GET ladder的前一tier可能已经发送，后续tier才被限速；结果必须如实报告
已发生请求。package没有直接公网网络；LLM CLI authoring网络属于另一执行边界，不应与accepted runtime
helper policy混为一谈。

普通Site-AI fetch默认不创建capture或Artifact；只有package显式选择archive capture才进入持久replay
settlement。session/proxy state本身也不等于内容已归档。

## 明确限制

- helper-only egress不是完整 hostile-code sandbox；任意表数据仍可被放入获准的公网helper请求。
- 没有人工挑战队列或浏览器扩展。
- 没有 solver 服务可用性 SLA；真实第三方站点需要 opt-in live smoke。
- session/proxy 状态不等于 capture 持久成功；正式 capture 仍必须通过 Artifact、数据库和 replay settlement。
