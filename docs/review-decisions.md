# Review Decisions and Improvement Plan

## Purpose

This document tracks major architecture corrections and the reasons behind the current script-driven design.

> **路由模型已修正**：本文最初把"外部 Python router 文件，不是路由表"作为路由决策。当前主文档已将受治理的 route package selection 确立为默认主路径；没有治理选择时直接使用已注册 requests baseline。顶层外部 router 文件、`router_admin.py` 和 `/api/router` 已删除，历史 `script_routes` 表已退休。本文其余决策仍然有效。

## Confirmed current decisions

- The crawler is script-driven rather than centered on generic extractor-version tables.
- 路由优先使用受治理的 route package selection；对未进入治理路径的域名，执行已注册的 `domain/requests_baseline.py`。历史 `script_routes` 表已退休。
- Domain modeling uses two tables:
  - `apex_domains`
  - `full_domains`
- URL identity lives in one `urls` table.
- URL uniqueness depends on:
  - `full_domain_id`
  - `scheme_code`
  - `method_code`
  - `path` including query and excluding fragment
- Captures are split into:
  - `get_captures`
  - `post_captures`
- Artifacts are stored in one table:
  - `artifact_files`
  - `artifacts`
- A GET capture has one response artifact.
- A POST capture has one request artifact plus one response artifact.
- Duplicate artifacts are reused using `(size, hash)`.
- `render_view(capture_id)` is the only render surface.
- Scripts initially simulate DDL.
- Real DDL requires:
  - at least 10 successful self-validated trials
  - plus human review metadata
- Scheduling state is carried on the `urls` table (no separate `crawl_frontier` table).
- Generated scripts can be registered and optionally wired into the router automatically.
- 路由真相属于"治理选择 + baseline 默认执行"这一运行时组合，而不是单一数据库表。

## Immediate implementation priorities

### P0. Keep the main program thin
The main program should stay limited to:
- resolving governed route package selection or the registered baseline script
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
- generated-script workflow results

## Deprecated direction

The following older direction is no longer the target architecture:
- generic extractor-version tables
- generic snapshot tables
- generic parsed-page/comment/link/text tables as required core structure
- a separate archive replay surface

## Recommended next steps

1. deepen generated script specialization
2. strengthen runtime domain/apex-domain grouping and fairness logic
3. enrich script review details and generated workflow history
4. keep cleaning old architecture remnants where they still confuse the current design
