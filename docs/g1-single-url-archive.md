# G1 — Pillar 1: 单 URL 归档端到端

最后更新：2026-05-26（G1 完成）

## 目的

把"提交一个 URL → 抓取 → 持久化 → 在本地重新渲染原页"的最短路径跑通，
让支柱 1（Wayback 式归档）从架构图变成可触发的命令。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 单 URL capture 能保存证据并只用本地数据 replay | `archive-url`、artifact storage、GET/POST capture、charset-aware render、replay-capture 已接通；`tests/integration/test_capture_replay_search_smoke.py` 覆盖本机 capture → storage → replay → metadata search | replay QA 和 storage health 仍可继续扩展诊断 |
| 归档面不承诺 WARC/WACZ 或正文搜索 | capture manifest、dependency/readiness、metadata-only search 已对齐 | replay QA 和 storage health 仍可继续扩展诊断 |
| 无专用 governed selection 时使用稳定默认包 | `site_packages/0/router.py → 0.py` 同时支持 GET/POST；浏览器能力走 provider/orchestrator | 需要 JS 的站点仍应通过 provider 或专用 route package 显式接入 |

## 入口

### CLI（推荐）

```bash
set -a && source .env.local && set +a
python3 -m webarchiver.main archive-url "http://zentan.web.fc2.com/menu.html" \
    --save-render .artifacts/zentan.html
```

或：

```bash
make archive-url URL='http://zentan.web.fc2.com/menu.html' \
    SAVE_RENDER=.artifacts/zentan.html
```

返回 JSON：

```json
{
  "url": "http://zentan.web.fc2.com/menu.html",
  "capture_id": 11,
  "capture_kind": "get",
  "script_id": 0,
  "script_path": ".../scripts/site_packages/0/0.py",
  "result": {
    "artifact_id": 6,
    "capture_id": 11,
    "capture_kind": "get",
    "discovered_count": 22
  }
}
```

随后 `.artifacts/zentan.html` 会保存 `render_capture(capture_kind, capture_id)` 的输出（Shift_JIS
站点会被正确解码，参见 §charset detection）。

### 重新渲染已归档 capture

```bash
python3 -m webarchiver.main replay-capture --kind get --id 11 \
    --output .artifacts/zentan-replay.html
# 或
make replay-capture KIND=get ID=11 OUTPUT=.artifacts/zentan-replay.html
```

### HTTP

`POST /api/scripts/{script_id}/trial-batch` 已经可以接受一组 URL 进入归档管道。
单 URL 直接走 CLI 即可；本期没有引入新的 HTTP archive endpoint，避免在 governance
层之外开新的写入面。

## 运行时路径

```
ArchiveService.capture_url(db, url)        (application/archive_service.py:96)
  └─ ScriptExecutionService.execute_url    (application/script_execution.py:71)
     ├─ 1. apex 命中专用 route package → governed route + trial 流程
     └─ 2. 无专用 selection → scripts/site_packages/0/router.py → 0.py
        └─ SiteScript provider/orchestrator → method-aware transport
           └─ httpx GET/POST → CaptureResult{raw_bytes, status_code, headers, html?}
        ↓
   BaselineCrawlerScript.capture_url
      ├─ 写 get_urls / post_urls / apex_domains / full_domains
      ├─ 写 artifacts (payload 落到本地 packfile artifact storage)
      ├─ 写 get_captures (含 final_url, http_status, content_type_code)
      ├─ 抽链经概率准入攒批批量写 get_urls 行（分数落列，无独立 frontier 表）
      └─ upsert_replay_urlkey_capture_index
```

## Charset detection（G1 内引入）

之前 `webarchiver.replay.render_interpretation.build_render_context` 只尝试 UTF-8 解
码。日文 fc2 站点几乎都是 Shift_JIS，会触发 fallback stub "utf-8 decode failed"，
导致 replay 看到的是空壳。

修改后：

1. 如果 content type 是文本型（text/\*, application/json|xml|xhtml+xml|javascript
   |ld+json|rss+xml|atom+xml, image/svg+xml），按以下顺序尝试解码：
   - `Content-Type: ...; charset=X` 中的 X
   - `<meta charset="X">` 或 `<meta http-equiv="Content-Type" content="...charset=X">`
   - 静态后备：utf-8 → shift_jis → euc_jp → gb18030 → cp1252
   - 全部失败时输出 `decode_error_summary="utf-8 decode failed"`（保留旧契约）
2. 如果 content type 是二进制（application/octet-stream, image/\*, video/\*…），
   只尝试严格 UTF-8，失败即报 "utf-8 decode failed" — 保留原行为，避免误把二进制
   渲染成 cp1252 乱码。

回归测试见 `tests/unit/test_render_interpretation.py`：
- `test_build_render_context_decodes_shift_jis_text_html_via_header_charset`
- `test_build_render_context_decodes_shift_jis_via_meta_charset_when_header_missing`
- `test_build_render_context_skips_encoding_fallbacks_for_binary_content_type`

## 端到端验证（2026-05-26）

主题 `マリア様がみてる` 的三个 seed 全部跑通：

| seed | capture_id | rendered bytes | discovered links |
|---|---|---|---|
| http://zentan.web.fc2.com/menu.html | 11 | 4 355 (Shift_JIS) | 22 |
| https://www.baka-tsuki.org/project/index.php?title=Maria-sama_ga_Miteru | 9 | 149 826 (UTF-8) | 633 |
| http://wato.skr.jp/marimite-tt/?continueFlag=... | 10 | 9 406 | 47 |

## 已知遗留 / 不在 G1 范围

- 浏览器扩展已整体删除（连同 human handoff 链路，见 2026-07-10 GET/POST 分离重构）；G1 限于 CLI/HTTP 主链路。
- 默认 `0.py` 同时支持 GET/POST；认证、captcha、Cloudflare 与浏览器升级位于 provider/orchestrator 边界。
- Playwright 渲染路径（需要 JS 的页面）需 `playwright install chromium`；需要浏览器时应由 provider 或专用 route package 显式升级。
- route package 治理路径仍按 `application/script_execution.py` 中 execute_url 的默认路由回退逻辑工作，
  G1 没有改动。

## 下一步

G2 把"调度→抓取→主题打分→重排队列"循环跑起来；同一组 seed 接 topic profile
`マリア様がみてる`，frontier worker 自动展开。
