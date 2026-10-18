# G1：显式单 URL 保存与离线回放

G1 通过当前 package 保存指定 GET/POST，再从已验证的 Capture/Artifact graph 离线回放。
API、CLI 和 seed 共用唯一 PackageRuntime，内容保存由 package 显式决定。

## 入口

先启动 `make local-serve`，另一个终端执行：

```bash
make archive-url URL="https://example.com/"
```

CLI 请求现有 `POST /api/archive/captures`。HTTP 的 method 字段使用小写：

```http
POST /api/archive/captures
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

HTTP 的 body 是 UTF-8 文本；需要其他 bytes 表示时由 package 自己使用 SDK。GET 不能附带 body/content_type。
可选 `proxy_url` 由本次 package capture 传给 HTTP helper。

```text
HTTP 参数与 canonical URL
→ 当前 apex/package
→ 共享 Runtime 调用 router.select(..., "capture_url", ...)
→ package 显式抓取与保存
→ 返回 CaptureRef、普通结果或 None
```

默认 `DefaultSiteScript.capture_url` 抓取并保存；package 可改写存储行为或返回 `None` 表示 skipped。
Package 0 的 blacklist 路径不会发起 GET/POST 抓取。成功返回 CaptureRef 时，API 输出 capture kind、十进制字符串 ID 和
完成时间；不能仅因 HTTP 请求完成就假定 package 一定保存了正文。

## 写入与失败

唯一第一方 CaptureWriter 负责规范化、identity、URL 锁、Artifact 存储和 Capture 行。一次 package 根事务写入
对应 domain/URL、response Artifact、GET/POST Capture；POST request Artifact 直接由 Capture 引用，不增加中间实体。

`archive.store(response, *, if_changed=False)` 将已取得的响应交给宿主保存，
始终返回 `ArchiveStoreResult(capture, created)`。默认创建历史 Capture；`if_changed=True` 对相同 request identity
的规范化 bytes、content type、status 和 final URL 比较，相同则复用旧 Capture。Capture ID 使用响应携带的获取完成时间和
SDK HTTP/browser 实测耗时，转换和入库不重新计时。Artifact 的内容身份负责跨 Capture byte 复用，package 的站点原生 identity
和语义版本仍由 package 自己决定。

API 不在 Runtime 返回后另写一份内容事务。正常返回均提交 package 根事务，异常回滚；返回值在 COMMIT 前完成序列化。
回包丢失或进程退出不能证明回滚，重试可能重复已有写入；先查询相应业务事实，客户端不自动重发。
validation 使用 archive helper 时只回滚其数据库根事务，不撤销网络、文件或额外连接效果。

标准 HTTP helper 使用宿主共享连接池，每次显式 GET/POST 预约一次 apex quota，cookie 不跨调用保留，deadline 传入网络请求。
SDK `http`/`browser` 获取 bytes 本身不创建 Capture；保存发生于显式 archive/Artifact/SQL 调用。

## Identity 与回放

URL 只有 `canonical_wire_url` 一种身份。GET key 为 `(full_domain_id, is_https, path_digest)`；POST endpoint
另含规范 request content type，request body 属于 Capture 请求身份。query 顺序和 reserved escape 保持其身份语义。
完整整数、Content-Type 与 packfile 格式见[持久化原则](persistence-principles.md)。

GET/POST 始终用 `CaptureRef(kind, id)` 区分。Capture ID 允许 0，浏览器 JSON 使用规范非负十进制字符串，避免精度损失。

分享入口为 `{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}`。APP origin 返回 wrapper，独立 REPLAY origin
提供 payload。GET 按 URL 与目标时间选已存 Capture，POST 还匹配规范 Content-Type 和完整 request bytes。
HTML/CSS/JavaScript 资源重写到归档读取路径，缺失或损坏的 graph 返回失败，不回源。
历史分页使用 `GET /api/archive/history`；底层 GET 分页查询曾称 Timemap，当前没有独立 Timemap/Timegate HTTP 端点。

离线读取不要求服务运行：

```bash
make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html
```

这个命令只读取现有 Capture/Artifact，输出 HTML，不创建 Runtime 或发起网络抓取。
package render 是另一条经 router 执行的自定义展示路径，默认只读归档；其 normal return 仍遵循 live 调用的 COMMIT 规则。

验证应覆盖 package-only GET/POST 写入、条件保存复用、真实提交/回滚及回包丢失、GET/POST identity 不混淆、缺失不回源，
以及 Artifact 故障不产生可被当作完整数据读取的半个 graph。最终结果见[现状](current-state-and-architecture-debt.md)。
