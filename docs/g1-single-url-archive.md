# G1：单 URL 归档与回放

G1 是最短的 capture -> Artifact -> replay 路径。它保存归档证据并从本地数据重新渲染，不承诺 WARC/WACZ 或正文搜索。

## CLI

归档单个 URL：

```bash
set -a
source .env.local
set +a
python3 -m webarchiver.main archive-url "https://example.com/" \
  --save-render .artifacts/example.html
```

等价 Make 入口：

```bash
make archive-url URL="https://example.com/" SAVE_RENDER=.artifacts/example.html
```

命令返回 `url`、`script_id`、`capture_kind`、`capture_id`、Artifact/capture 结果和有界 discovery 摘要。不要依赖脚本返回的任意 dict 推断持久成功；平台只接受 runtime 的 typed capture settlement。

重新渲染已保存 capture：

```bash
python3 -m webarchiver.main replay-capture --kind get --id 11 \
  --output .artifacts/capture-11.html
make replay-capture KIND=get ID=11 OUTPUT=.artifacts/capture-11.html
```

`render_capture(capture_kind, capture_id)` 只读取已保存数据，不访问线上网络。`render_view(capture_id)` 只是旧 GET hook，不应用于区分不明确的 capture。
上述命令是本机精确 capture 诊断；可分享的浏览器回放地址为 `/render/{unix_seconds}/{original_url:path}`，它按 URL 历史选择 capture，不暴露 capture ID。

## 运行路径

```text
ArchiveService.capture_url
  -> ScriptExecutionService.execute_url
  -> apex route_script_id 对应的 route package
     -> 未专门选择时使用 scripts/site_packages/0/router.py -> 0.py
  -> typed request transport / CaptureOrchestrator
  -> script 保存 URL、Artifact 和 GET/POST capture
  -> settlement 直接校验 capture/URL/domain/request body/Artifact/content-type 关系
  -> HTML 候选经发现准入批量写 get_urls
```

`script_id=0` 是合法、可修改的默认 package，不是“未路由”哨兵，也不回退到旧顶层 router 或 requests baseline 路由流。

## GET 与 POST

- GET 响应字节写 Artifact，`get_captures.artifact_id` 引用该响应。
- POST 端点身份只由 `(full_domain_id, scheme_code, path, request_content_type_code)` 决定。
- POST body 写 Artifact，再归一化为 `RequestBody`；`post_captures.request_body_id` 引用请求，`response_artifact_id` 引用响应。
- POST 由脚本显式 fire-once，不进入 GET frontier，也不自动重试。
- replay 不维护派生 URL-key 投影：GET 按精确 URL 身份解析 `get_urls`，通过 `get_captures.url_id` 读取已完成候选并以 O(k) 选择最近秒；POST 还要求归一化后的 content type 与请求体字节身份精确匹配。

## 文本解码

replay 对文本 payload 依次使用 HTTP charset、HTML meta charset 和受控 fallback（包括 UTF-8、Shift_JIS、EUC-JP、GB18030、CP1252）。二进制类型不尝试宽松文本 fallback，避免把任意 bytes 渲染成乱码。

解码只影响 render interpretation；Artifact 始终保存 transport 原始字节。

## HTTP 与验证

`POST /api/captures/execute` 是普通单 URL 写入口，支持 GET/POST capture；POST 使用 `request_method`、`request_body` 和 `request_content_type` 表达请求。`POST /api/scripts/{script_id}/trial-batch` 则是受治理的批量 trial 入口，不能与普通持久 capture 混同。CLI 仍是本机单 URL 归档入口。

本机 capture/replay/search smoke 位于 `tests/integration/test_capture_replay_search_smoke.py`。第三方网络测试必须显式设置 `WEBARCHIVER_LIVE_SMOKE=1`；默认单元测试不访问外网。

## 限制

- 需要 JavaScript 的页面必须由脚本/provider 显式进入 Playwright/browser tier。
- 认证、captcha、Cloudflare、proxy 和 blocked 语义见 `docs/g5-fetch-escalation-antibot-design.md`。
- metadata search 不索引正文。
- Site-AI trial capture 不等于 public durable capture；只有完成 public settlement 的 capture 才能推进正式 URL 成功事实。
