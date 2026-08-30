# Site-AI Operation Lifecycle Matrix

Site-AI 的 worker 是 fully trusted disposable process。这个矩阵描述生命周期和可证明的正确性边界，不把 worker
写成 sandbox、权限降级或网络隔离设施；它明确不是权限边界。

| Boundary | 当前契约 | 必须验证 |
|---|---|---|
| Source | DB-current/candidate/activation/manifest resolver 各自 pin exact commit/deployment revision | 一个 operation 不混读两个 revision；不可读或冲突 fail closed |
| Envelope | `OperationEnvelope` 只含 typed operation 和可选 trace ID | 输入/输出严格 JSON、有界、无半帧成功 |
| Process | 一个 worker 只处理一个 operation | result 交付前 worker 退出，已知 process group 被 reap；失联进入 recovery |
| Database | worker 打开 direct root transaction；标准 `ctx.db` 绑定该 transaction | completed settlement 前连接保持有效；unknown 由 durable facts 重读 |
| Direct effects | package 可另开连接、网络、文件和 subprocess | 文档、review、日志不把这些效果误称为可回滚或 exactly-once |
| Process URL | route → handler → typed result → baseline CAS | completed/skipped/deferred/exception 四种路径各自结算，deferred 不写 processing |
| Periodic | task 由 `crawl_plans.site_ai_package_id` 直接 pin | schedule version/token stale 不复活已删除 owner；task 异常用独立 failure CAS |
| Frontend | manifest-addressed `frontend.handle`，静态文件由 Web 读取 | currentness admission、stale 409、expired 410、COMMIT unknown 不自动重试 |
| Render | Web 先验证 URL + `CaptureRef` graph，再调用 handler | GET/POST 同值 ID 不混淆；RenderResult media/status 合法 |
| Shutdown | close root context，等待/终止已知 worker，再释放 slot | cleanup 失败不会覆盖原始 failure；剩余 futures 仍被收尾 |

普通 deadline、result/frame 限制和 reaping 是可用性措施。它们不保证包代码无法访问服务、脱离已知 process tree 或绕过
标准 adapter。只有 source/review/CAS/typed graph facts 构成平台可验证的正确性门。
