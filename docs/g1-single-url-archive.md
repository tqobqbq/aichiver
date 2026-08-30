# G1：显式单 URL 归档与回放

G1 是明确选择的 `URL/request body → Artifact → capture → replay` 路径。它与普通 Site-AI routed fetch
分离：普通 fetch 默认不写任何内容，只有 package/operator显式调用 archive-capture API才进入 G1。

## HTTP 入口

```http
POST /api/archive/captures
Content-Type: application/json

{
  "url": "https://example.com/",
  "method": "GET"
}
```

POST archive需要明确body和Content-Type：

```json
{
  "url": "https://example.com/api",
  "method": "POST",
  "body": "{\"id\": 1}",
  "content_type": "application/json"
}
```

控制台 Archive/Crawl页面或 package `ctx.archive.capture(...)` 使用同一显式语义。mounted operator写入口
是`POST /api/archive/captures`；普通router没有隐式capture适配层。

## 写入边界

一次成功显式archive transaction原子创建或关联：

- domain和GET/POST URL identity；
- response Artifact；
- GET或POST capture；
- POST时的request Artifact和规范Content-Type；`post_captures.request_artifact_id`直接引用该
  Artifact，不建立request-body中间实体。

GET identity是`(full_domain_id, is_https, path_digest)`；POST identity另含
`request_content_type_code`。`path`包含query、不含fragment，`path_digest`是canonical path+query的
完整XXH3-128，以原生UUID定长保存；命中后仍逐字节复核原始`path`。POST body不参与endpoint identity，只参与该次
capture的request identity。

输入先统一为`canonical_wire_url`，再派生domain/path并持久化。archive写入、查询、回放和Memento只读取
这一种identity；不尝试Unicode旧格式、percent-decoded变体或`equivalent_persisted_urls`。`%2F`、`%23`
等reserved escape和query顺序保持身份语义，canonical未命中即本站未命中。

Artifact按单列UUID `content_key`（40-bit size + 88-bit hash）复用，命中不复读payload。平台不创建统一record、package provenance或
正文去重签名。

## 与 Site-AI runtime 的关系

```text
router.route → handler.process_url / lifecycle.prepare / lifecycle.trial
  ├─ ctx.http / ctx.browser                → direct in-process fetch, memory only
  ├─ ctx.urls.submit                       → GET frontier only
  ├─ ctx.store_artifact                   → explicit bytes only
  ├─ ctx.db                               → explicit SQL only
  └─ ctx.archive.capture/store_response   → G1 replayable graph
```

package ID、candidate commit OID或handler返回值不会自动进入capture。Validation调用archive API可能产生受当前
transaction控制的项目数据库写入，但网络/外部效果仍不可rollback；正式持久成功必须等待transaction
settlement明确完成。

图中的 direct networking、root transaction 和 `CaptureRef` 语义见 `docs/script-runtime.md` 与
`docs/security.md`。worker 是 fully trusted；context adapter 不构成网络或数据库权限边界。

## 回放

可分享URL为：

```text
{APP_ORIGIN}/render/{unix_second}/{canonical_wire_url}
```

APP origin返回wrapper，REPLAY origin返回payload；二者必须不同。GET按精确URL identity取得已持久化capture
候选。ordinary nearest 对`(url_id,id)`复合索引做目标秒边界左右各一个`LIMIT 1` probe，最多验证两条候选，
再按完成秒距离选择；等距取较早秒，同秒不承诺最小ID，也不加载该URL的完整历史。POST replay还要求URL、
规范Content-Type和完整request bytes匹配。

Capture数据库身份是非负`BIGINT`，`0`合法；公开JSON一律输出canonical nonnegative
decimal string（`"0"`合法，`"00"`非法），避免超过JavaScript `2^53-1`后的精度损失；数据库和
Python内部继续使用整数。

回放只读取已保存数据：

- 未归档资源返回本站缺失/失败，不回源；
- Timemap/Timegate只覆盖GET；
- HTML/CSS/module和动态请求改写到REPLAY origin；
- Artifact损坏fail closed；
- 文本解码只影响render interpretation，不改变保存的原始bytes。

## CLI 与验证

本机CLI的精确命令以`python3 -m aichiver.main --help`和当前parser为准；不要从历史script ID、trial
endpoint或render hook推断API。HTTP mounted真相见`docs/api-route-inventory.md`。

核心integration应证明：

- 显式GET/POST archive原子写入并可离线回放；
- 普通GET/POST/Playwright routed fetch前后内容表和object bytes不增长；
- replay缺失不回源；
- database/Artifact故障不会生成半个capture graph。

平台不提供WARC/WACZ或正文搜索。
