# Operator Console 运维指南

本文说明当前单实例、单主题、无登录控制台的日常用法。界面文案固定为英文；部署、安全和数据语义
分别以 `docs/setup-local.md`、`docs/security.md` 和 `docs/persistence-principles.md` 为准。

## 访问与运行边界

先运行 `make frontend-build`，再启动 API。控制台位于 `APP_ORIGIN`，可直接打开以下七个稳定路径；
刷新、前进和后退不会丢失页面。系统没有用户、角色或管理员层，只应部署在可信网络。

严格回放需要两个不同 origin：

- `APP_ORIGIN` 提供控制台和可分享的 replay wrapper；
- `REPLAY_ORIGIN` 只提供 iframe 内的存档 payload，不挂载控制台 API。

两个 origin 可以指向同一个 ASGI 进程和数据库。浏览器必须能解析并通过 HTTPS 访问这两个名称；反向
代理必须原样保留 Host、scheme、raw path 和 query。

## 七个页面

| Path | 页面 | 日常用途 |
|---|---|---|
| `/overview` | Overview | readiness、schema、worker、存储、frontier、Site-AI 和近期执行摘要 |
| `/archive` | Archive | 搜索 URL 身份、遍历完整 GET/POST 历史、查看 dossier、生成回放链接 |
| `/crawl` | Crawl | 手工 GET/POST、frontier retry/suppress、domain、crawl plan 和 execution trace |
| `/scripts` | Scripts | 源码、diff、CAS 保存、LLM draft 生命周期和 Site-AI package 治理 |
| `/data` | Data | 表规模、列定义、存储估算和受控的服务端分页浏览 |
| `/review` | Review | Topic Relevance 及四类 append-only 人工标签、历史与纠错 |
| `/settings` | Settings | 白名单运行参数的 default、override、active、pending 和 reset |

每页有独立 loading、empty、error、stale 和 retry 状态。顶栏 Auto refresh 只刷新当前页面的数据；手动
刷新也不会使其他页面的 query 失效。

## Archive 与离线回放

Archive 先搜索 URL identity，再按 cursor 加载其完整 capture 时间线。时间输入和普通 API 输出均使用
非负整数 Unix 秒；数据库仍保存 timezone-aware `TIMESTAMPTZ`。

GET 分享地址为：

```text
{APP_ORIGIN}/render/{unix_second}/{raw_original_url}
```

目标秒不必精确命中。后端在该 URL 的已完成 GET capture 中选择绝对时间距离最近者；等距选较早者，
同秒选较小 capture ID。Timemap 和 Timegate 只含 GET。

POST 没有可单独打开的分享页面。归档 JavaScript、fetch、XHR 或 form 发出 POST 时，REPLAY origin 按
规范 URL、Content-Type 和规范化后的完整 request bytes 查找历史 POST capture；不匹配就返回本站错误。
multipart boundary 在捕获与回放两侧统一规范化。

HTML、CSS、module URL 和常见动态浏览器请求会被改写到 REPLAY origin，CSP 对遗漏面 fail closed。未抓取
资源显示本地缺失或失败，绝不会回源。外层 wrapper 与 payload origin 不同是该保证的一部分，不要把
两个 origin 合并。

## Crawl

Manual Capture 支持 GET 与 POST。POST 需要显式 Content-Type 和 request body；结果会显示 capture 或
结构化失败原因。Frontier 列表支持稳定 cursor、run-next、retry 和带人工原因的 suppress。Domain、
Crawl Plans 和 Executions 各自分页；选中执行事实后可查看 capture trace。

POST 是 fire-once 请求，不进入 GET sweep，也不会由框架自动重试。操作按钮处于 pending 时会禁用，
避免重复提交。

## Scripts 与 LLM 修改

Files 将受控文件分为：

- Hand-written Domain：`scripts/domain/*.py`，可人工 CAS 保存；`__init__.py` 不提供 LLM 修改；
- Generated：只读，可查看完整源码和真实 unified diff；
- Approved Knowledge：`scripts/site_packages/knowledge/**/*.md`，可人工或通过受控 LLM draft 修改；
- Review Notes：`global_prompt.md` / `global_notes.md`，是 legacy review asset，不会自动成为 agent 知识；
- Site-AI Packages：package 文件只读，修改继续走 rewrite、trial、review 和 promotion gate。

人工保存携带读取时的 SHA-256。目标已变化时后端返回 `409`，必须重新读取后再改，不能覆盖并发修改。
Python 保存前编译，Markdown 必须非空；最终替换使用同目录临时文件和原子 rename。

Create draft 只提交异步 `llm_jobs`。后台 worker 将 job 从 queued 推进到 running，再生成受限 draft、diff、
validation 和 trial 证据。模型不能直接覆盖生产文件。只有 completed job 可由人 Apply 或 Reject；Apply
再次校验 base digest 且只能成功一次。进程重启后，超时 running job 会回到队列。当前运行中的 Python
frame 不热替换，下一次 loader 读取新指纹时使用新版本。

## Data 与 Review

Data 默认使用 PostgreSQL planner estimate，不为大表自动执行精确 `COUNT(*)`。筛选、排序和 keyset
分页均在后端完成；credential 等敏感列遮蔽，artifact 正文不内联，也没有任意 SQL 控制台。

Review 聚合五类判断：Topic Relevance 使用 `topic_page_labels`，继续影响已有主题学习链路；Capture
Quality、Search Relevance、Link Importance 和 Extraction Quality 写入 `human_labels`。通用标签是
append-only，人为纠错通过追加新记录完成，当前值取 `(created_at, id)` 最新者。除 Topic Relevance 外，
其他标签在出现明确消费者前只代表可查询的人类事实，不应理解为已经改变模型或调度。

## Settings 生效方式

每项同时显示环境 default、数据库 override、当前 active 和等待生效的 pending。Reset 只删除 override，
回到环境 default。

`next-run` 参数在下一次 capture、page、plan slice 或模型更新边界读取：

- `plan_max_fetches`、`plan_max_seconds`；
- `default_request_timeout_seconds`、`default_playwright_timeout_seconds`；
- `max_link_candidates_per_page`、`frontier_model_save_every_updates`；
- `escalation_enabled`、`escalation_max_tiers`、`proxy_pool_enabled`、`proxy_cooldown_seconds`；
- `worker_capture_timeout_seconds`。

以下参数修改后保持 pending，必须重启对应进程/组件：

- `crawl_workers`：crawl pool；
- `plan_workers`：plan pool；
- `worker_max_processes`：worker executor；
- `sweep_min_round_interval_seconds`：sweep runner。

连接串、密钥、artifact 路径、multipart boundary、host/port 和隔离配置只读且按需遮蔽，必须通过环境配置
并重启。multipart boundary 是持久请求身份的一部分，不能在已有数据上随意更换。

## 验证与排障

```bash
make test
make frontend-test
make frontend-build
make local-schema-drift-check
make local-readiness
```

常见问题：

- 根页面提示 frontend 未构建：运行 `make frontend-build` 后重启服务；
- replay wrapper 打开但 iframe 失败：核对两个 origin、DNS/TLS、Host 转发和 raw request-target 保留；
- archived resource 为 404：确认该 URL/capture/artifact 已持久化；系统不会用 live site 兜底；
- 设置显示 pending：按行内 restart target 重启对应服务；
- 文件保存为 409：目标 SHA-256 已变化，重新读取并重新应用修改；
- LLM job 长时间 running：API worker 会恢复超过 stale 阈值的 job；先检查 `/health` 中的 worker 状态；
- 表行数与预期略有差异：统计页显示 planner estimate，数据分页结果才是实际行事实。

当前挂载的精确 HTTP 面见 `docs/api-route-inventory.md`。
