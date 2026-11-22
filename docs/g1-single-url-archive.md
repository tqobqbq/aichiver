# G1：显式单 URL 保存与离线回放

G1 通过当前 package 保存指定 GET/POST，再从已验证的 Capture/Artifact graph 离线回放。
API、CLI 和 seed 共用唯一 PackageRuntime，内容保存由 package 显式决定。

## 入口

先启动 `make local-serve`，另一个终端执行：

```bash
make archive-url URL="https://example.com/"
```

CLI 请求现有 `POST /api/archive/captures`。手工 HTTP 写请求的 `Origin` 必须与配置的 APP origin 相同；
下例中的 `{APP_ORIGIN}` 需替换为该值。HTTP 的 method 字段使用小写：

```http
POST /api/archive/captures
Origin: {APP_ORIGIN}
Content-Type: application/json

{"url":"https://example.com/","method":"get","max_seconds":300}
```

POST 示例：

```json
{
  "url": "https://example.com/api",
  "method": "post",
  "body": "{\"id\":1}",
  "content_type": "application/json",
  "max_seconds": 300
}
```

JSON 的 `body` 是 UTF-8 文本，编码后最多 **1 MiB**；超限在提交请求前返回 413，不按字符数计量。
需要其他 bytes 表示时由 package 自己使用 SDK。GET 不能附带 body/content_type。
可选 `proxy_url` 由本次 package capture 传给 HTTP helper。

```text
HTTP 参数与 canonical URL
→ 持久化显式 Capture 请求并解析当前 apex/package
→ CaptureRequestRunner 经共享 Runtime 调用 router 的 process_url(request)
→ package 显式抓取与保存；返回 page 时由宿主完成通用分析
→ 结算并返回请求回执及已有的归档引用
```

显式请求、seed 与 frontier 共用 `process_url(request)`，不附加分析开关。默认 `DefaultSiteScript.process_url`
抓取并保存原始响应，返回 `ProcessUrlResult`；package 可自行选择存储行为及 completed/skipped/deferred 等结果。
显式 GET 与 frontier 共用处理事实、主域计数及自动生成判断；POST 不进入普通 GET sweep。
主域黑名单由宿主在路由与调度边界处理，显式请求以 skipped 结束，不交给 Package 0 发起 GET/POST。
请求回执及返回的 Capture 引用才说明实际保存结果；不能仅因 HTTP 请求返回成功就假定正文已经归档。
回执包含 `request_id`、规范 URL 与 `status`，后续通过 `GET /api/archive/capture-requests/{request_id}` 查询已有请求。
`deferred` 保存下一次执行时间，向调用方返回 pending；后台 Crawl 关闭的 manual mode 仍运行显式请求的到期重试和 workflow，
只停普通 frontier/periodic 驱动。控制台只在 pending/running 时每 2.5 秒 GET 轮询，终态停止；不因 pending 或响应丢失自动重发 POST。
已 failed 或重启后恢复为 indeterminate 的请求不自动重新执行，尤其不能重新向源站发送不确定的实时 POST。

立即 completed/skipped 返回 201，pending/running 返回 202。提交接口按最终回执分类：未附更具体分类的业务 failed
返回 502；已保存 failed 的 `failure_kind` 为 script、timeout、host、unexpected 时，分别返回 502、504、503、500；
`result.status=settlement_failed` 返回 503。无论 HTTP 先执行还是 worker 先完成，都使用同一分类规则。已保存请求的这些
非 2xx 响应仍携带请求回执，不能丢掉 `request_id` 后显示上次成功；即时意外程序错误仍向外传播，不伪装成已知失败。
GET 请求状态只读取已有回执，缺失返回 404，不重新执行请求。

只有最终请求状态提交成功后，显式结算失败才保存为 `result.status=settlement_failed`、请求 state=failed。
若该提交也失败，以实际落库状态为准；启动恢复把遗留 running 改为 indeterminate，不自动重新执行。
`settlement_failed` 不是 `GetUrlErrorKind`，也不证明已提交的 package 数据不存在；不虚构 processing 事实或终态回执。

## 写入与失败

唯一第一方 CaptureWriter 负责规范化、identity、URL 锁、Artifact 存储和 Capture 行。一次 archive SDK 阶段将
对应 domain/URL、response Artifact、GET/POST Capture 在同一事务内写入，锁保持至该阶段提交；
POST request Artifact 直接由 Capture 引用，不增加中间实体。一个普通 package 调用可包含多个分别提交的 SDK 阶段，
不能把整个调用当成一笔可整体回滚的归档事务。

`archive.store(response, *, if_changed=False)` 将已取得的响应交给宿主保存，
始终返回 `ArchiveStoreResult(capture, created)`。默认创建历史 Capture；`if_changed=True` 对相同 request identity
的规范化 bytes、content type、status、url_kind 和 final URL 比较，相同则复用旧 Capture。Capture ID 使用响应携带的获取完成时间和
SDK HTTP/browser 实测耗时，转换和入库不重新计时。Artifact 的内容身份负责跨 Capture byte 复用，package 的站点原生 identity
和语义版本仍由 package 自己决定。

API 不在 Runtime 返回后另写一份内容事务。普通 live 调用按 SDK 阶段提交；异常、结果编码失败或后续结算失败
只回滚未完成阶段，不能撤销已经归档的内容。COMMIT 回执或响应丢失、进程退出都不能证明上次写入回滚；
重试可能重复已有写入，须先查询请求回执与相应业务事实，客户端不自动重发。
validation/lifecycle 使用外层原子事务：validation 最终回滚，activation prepare 与发布事实一同提交；
数据库回滚不撤销网络、文件或额外连接效果。完整边界见[Runtime 合同](site-ai-package-runtime-contract.md#阶段提交至少一次与不确定提交)。

标准 HTTP helper 使用宿主共享连接池，每次显式 GET/POST 预约一次 apex quota，cookie 不跨调用保留，deadline 传入网络请求。
SDK `http`/`browser` 获取 bytes 本身不创建 Capture；保存发生于显式 archive/Artifact/SQL 调用。

## Identity 与回放

URL 只有 `canonical_wire_url` 一种身份。GET key 为 `(full_domain_id, is_https, path_digest)`；POST endpoint
另含规范 request content type，request body 属于 Capture 请求身份。query 顺序和 reserved escape 保持其身份语义。
完整整数、Content-Type 与 packfile 格式见[持久化原则](persistence-principles.md)。

GET/POST 始终用 `CaptureRef(kind, id)` 区分。Capture ID 允许 0，浏览器 JSON 使用规范非负十进制字符串，避免精度损失。

分享入口为 `{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}`。APP origin 的 wrapper 仅支持 GET，独立 REPLAY origin
提供 payload。GET 按 URL 与目标时间选已存 Capture，归档 POST 表单仍可经 REPLAY origin 的 `/render/` 读取：
匹配规范 Content-Type 和完整 request bytes，必须提供 Content-Type，流式请求正文上限同为 1 MiB。
这条归档读取路径豁免 APP 写入 Origin 检查，不向源站再次发送 POST；它与禁止自动重试不确定的实时 Capture POST 是不同含义。
HTML/CSS/JavaScript 资源重写到归档读取路径，缺失或损坏的 graph 返回失败，不回源。
历史分页使用 `GET /api/archive/captures`，按 `capture_kind=get|post` 和 signed-int32 `url_id`，另接受 cursor/limit；
底层 GET 分页查询曾称 Timemap，当前没有独立 Timemap/Timegate HTTP 端点。

离线导出响应字节不要求服务运行：

```bash
make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
```

这个命令只读取现有 Capture/Artifact，导出经 Content-Encoding 解码的响应 bytes；它不是 HTML 渲染或资源重写命令，
也不创建 Runtime 或发起网络抓取。package render 是另一条经 router 执行的自定义展示路径，默认只读归档；
其 normal return 仍遵循 live 调用的阶段提交规则。

验证应覆盖 package-only GET/POST 写入、条件保存复用、真实提交/回滚及回包丢失、GET/POST identity 不混淆、缺失不回源，
以及 Artifact 故障不产生可被当作完整数据读取的半个 graph。最终结果见[现状](current-state-and-architecture-debt.md)。
