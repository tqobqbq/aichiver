# Review Decisions and Improvement Plan

## Purpose

This document tracks major architecture corrections and the reasons behind the current script-driven design.

> **路由模型已修正**：受治理的 route package selection 是主路径；没有专用选择时执行 `script_id=0` 的默认包。顶层外部 router 文件、`router_admin.py` 和 `/api/router` 已删除，历史 `script_routes` 表已退休。

## Confirmed current decisions

- The crawler is script-driven rather than centered on generic extractor-version tables.
- 路由从 apex 的 `route_script_id` 解析 package；默认值 `0` 是可执行、可修改的 route package。历史 `script_routes` 表已退休。
- Domain modeling uses two tables:
  - `apex_domains`
  - `full_domains`
- URL identity lives in one `urls` table.
- URL uniqueness depends on:
  - `full_domain_id`
  - `scheme_code`
  - `method_code`
  - `path` including query and excluding fragment
  - `request_body_id`, `request_retry_safe`, and exact `idempotency_key` when applicable (POST)

  > **2026-07-10 取代注**：以上两条已被 GET/POST 分离方案取代（`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` D1/D4/D5）：`urls` 单表拆为 `get_urls` / `post_urls`；`method_code` 由表名承载；`request_retry_safe`/`idempotency_key` 随 POST fire-once 删除，POST 身份收敛为端点级 `(full_domain_id, scheme_code, path, request_content_type_code)`，请求体只记录在 `post_captures` 上。
- Captures are split into:
  - `get_captures`
  - `post_captures`
- Artifacts are stored in one table:
  - `artifact_files`
  - `artifacts`
- A GET capture has one response artifact.
- A POST request body is normalized as `RequestBody(artifact_id, request_content_type_code)`; POST URL identity additionally includes its immutable replay policy and exact Idempotency-Key. Each POST capture references that request body plus one response artifact.

  > **2026-07-10 取代注**：POST URL 身份不再包含 replay policy / Idempotency-Key（`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md` D4/D5）：POST 为 fire-once，`post_urls` 身份是端点级四元组，实际请求体（含 Content-Type）随 `RequestBody` 记录在每条 `post_captures` 上。
- Duplicate artifacts are reused using `(size, hash)`.
- `render_capture(capture_kind, capture_id)` is the only unambiguous capture replay surface; `render_view(capture_id)` is a GET compatibility hook.
- Scripts initially simulate DDL.
- Real DDL requires:
  - at least 10 successful self-validated trials
  - plus human review metadata
- Scheduling state is carried on the `urls` table (no separate `crawl_frontier` table).
- Generated packages are materialized and registered by the site-ai generation flow; wiring into routing happens through package approval, which sets the apex's `route_script_id`.
- 路由真相属于"治理选择 + baseline 默认执行"这一运行时组合，而不是单一数据库表。

## Immediate implementation priorities

### P0. Keep the main program thin
The main program should stay limited to:
- resolving the apex-selected route package, with the registered executable `script_id=0` package as the default
- calling the script
- tracking trials and gate decisions
- exposing capture, render, router, domain-health, and frontier APIs

### P0. Make scripts the authoritative execution unit
Each script should own:
- URL crawling
- persistence of capture rows
- persistence of artifacts
- discovery of new URLs
- writing discovered URLs to the `urls` table
- rendering by `capture_id`

### P0. Keep DDL execution behind helpers
Scripts may manage their own tables, but must do so through controlled helpers so the system can enforce:
- simulate vs enabled mode
- trial counting
- human review gating
- auditing

### P1. Preserve queue state centrally
Even though scripts own domain behavior, the `urls` table remains a main-program-visible scheduling surface so iterative scheduling can continue to evolve.

### P1. Continue using codebooks for integers
Persisted integer dictionaries stay centralized for:
- scheme
- request method
- content type

### P1. Add observability for routing and domain health
The system now exposes:
- apex-domain health API
- script trial details
- site-ai package trial / review surfaces

## Deprecated direction

The following older direction is no longer the target architecture:
- generic extractor-version tables
- generic snapshot tables
- generic parsed-page/comment/link/text tables as required core structure
- a separate archive replay surface

## Recommended next steps

1. deepen generated script specialization
2. strengthen runtime domain/apex-domain grouping and fairness logic (**远期目标** — the g2 refactor deleted the politeness layer; rebuild only when a real need appears)
3. enrich script review details and package review history
4. keep cleaning old architecture remnants where they still confuse the current design
