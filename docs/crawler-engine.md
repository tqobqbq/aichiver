# Iterative Crawler Engine Framework

> **路由模型已修正**：受治理的 route package selection 是主路径；没有专用选择时执行可修改的默认包 `scripts/site_packages/0/router.py → 0.py`。`0` 是有效 `script_id`，不是“无路由”。顶层 `scripts/router.py`、`router_admin.py` 和 `/api/router` 已删除。

## Purpose

This document defines the current v1 crawler-engine framework after the move to a script-driven architecture.

The immediate priority is a clear execution boundary between:
- the main program
- crawler scripts
- shared queue/state tables

## Core execution model

1. The main program receives a URL.
2. 平台从 apex 行读取 `route_script_id`；专用包由包内 router 选脚本，没有专用选择时使用有效默认包 `site_packages/0/router.py → 0.py`。
3. The script crawls and persists its own capture and artifact data through controlled helpers.
4. The script may insert discovered URLs into the `get_urls` table.
5. The main program records trial state and gate information.
6. Rendering later uses the kind-aware `render_capture(capture_kind, capture_id)` entrypoint.
7. The frontier runner can later consume queued URLs and feed them back through the same routed execution path.

The script package is the primary capability boundary. Platform scheduler/frontier features are shared infrastructure that packages may use; they are not intended to replace trusted package-owned crawl policy. Trial packages receive isolated staging contexts until reviewed, while active packages can write formal package-owned state. Trial captures are evidence for review and do not update formal URL success/capture state or formal domain success/failure counters until promotion.

## Main-program responsibilities

The main program should remain thin.

It is responsible for:
- resolving the apex `route_script_id` and executable default package `script_id=0`
- loading scripts
- providing codebook helpers
- enforcing DDL gating
- keeping auditability
- exposing execution and render APIs
- retaining scheduling facts on the `get_urls` table
- consuming queued work through a frontier runner

It is not responsible for:
- a separate replay subsystem
- generic parsed-page/link/comment tables as mandatory core structure
- domain-specific table design inside scripts

## Script responsibilities

Each crawler script owns the domain-specific workflow.

Minimum hooks:
- `simulate_schema(script_id)`
- `apply_schema(script_id)`
- `capture_url(script_id, url, **kwargs)`
- `analyze_html(script_id, capture_kind, capture_id)`
- `render_capture(capture_kind, capture_id)`

Scripts may:
- crawl with GET or POST
- persist their captures and artifacts
- discover new URLs
- write discovered URL candidates to the `get_urls` table
- render the stored result later by `capture_id`

## Legacy explicit scripts

### Requests baseline (explicit use only; never the default fallback)
- no schema modification
- raw response stored directly as artifact
- all `src` and `href` values treated as discovered URLs
- render directly from the stored raw response artifact

### Playwright baseline
- same output contract as requests baseline
- same artifact and discovery behavior
- only the transport differs

### POST baseline
- stores request bytes and request Content-Type through one normalized `RequestBody`
- stores the response in `PostCapture.response_artifact_id`
- renders the response side through the same kind-aware render pipeline

## Domain and URL model

### Domains
Use two tables:
- `apex_domains`
- `full_domains`

`full_domains` points to `apex_domains` and stores the subdomain string.
For apex hosts, `subdomain = NULL`.

### URLs
GET and POST are split into two tables.

A `get_urls` row is unique by:
- `full_domain_id`
- `scheme_code`
- `path`

A `post_urls` row is an endpoint registry entry (endpoint dialect, no request
body and no scheduling columns), unique by:
- `full_domain_id`
- `scheme_code`
- `path`
- `request_content_type_code`

`path` includes query and excludes fragment. The HTTP method is carried by the
table name; there is no `method_code` codebook.

## Capture and artifact model

### GET flow
- one `get_capture`
- one `get_artifact` response payload

### POST flow
- one normalized `request_body` containing the request artifact reference and request Content-Type
- one `post_capture` referencing the same `request_body`
- one response `artifact`

POST is fire-once. A crawler script fires each POST explicitly during a GET
capture session (paging, search forms); it is never queued, retried, or leased.
The framework guarantees only that a single invocation is never auto-retried:
after a transport exception the ladder raises instead of re-dispatching, and a
challenge that would need a second request blocks with the first response
preserved. Endpoint identity is `(full_domain_id, scheme_code, path,
request_content_type_code)`; the exact request body lives on the
`post_capture` (via `request_body_id`), not on `post_urls`, so the same endpoint
called with different bodies produces several `post_captures` rows. HTTP
redirects are never followed automatically for POST, including
301/302/303/307/308; the 3xx response returns to the caller for an explicit,
origin-aware decision. GET remains retry-safe and continues to follow redirects.

Because the parent GET page is re-visited every sweep round, a script may re-fire
the same POST endpoint each round; endpoint-level idempotency is a usage contract
("POST only for read-semantic endpoints"), not a framework guarantee. A script
that needs endpoint dedup should query existing `post_captures` itself
(the `(request_body_id, url_id)` index is provided).

### Deduplication
Artifacts are deduplicated by `(size, hash)`.
A later capture may reference an already-known artifact instead of storing duplicate bytes again.

## Render model

There is one unambiguous capture replay path:
- `render_capture(capture_kind, capture_id)`

`render_view(capture_id)` remains only as a GET compatibility hook for older scripts.

Constraints:
- render must rely only on stored data
- render should approximate the original page as much as practical
- render must not fetch the live web
- session-reuse captures should be clearly labeled in the rendered view

## DDL gating model

Scripts may propose or manage their own tables, but real DDL is not immediately allowed.

Gate rules:
- new scripts start in simulate mode
- successful self-validated runs are recorded in `script_trials`
- real DDL requires at least 10 successful validated trials
- human review metadata must also exist on the script row
- route package trial writes stay inside the isolated trial schema; promoted script DDL remains behind `apply_schema()` and governance review

## Queue model

Scheduling facts are carried directly on the `get_urls` table rather than in a
separate frontier queue table. The `get_urls` table stores:

- `last_attempted_at`
- `last_success_at`
- `last_capture_id`
- `last_http_status`
- `last_error_kind`
- `consecutive_failures`

(plus admission scores `score`/`topic_score`/`uncertainty`,
`suppression_reason`, and `first_seen_at`/`last_seen_at`; page-content
signatures are not computed or stored.)

Scheduling is a two-stage rotating cursor sweep (`SweepFrontier`,
`src/webarchiver/application/sweep_frontier.py`). Stage one refills a
process-local FIFO `deque` from `get_urls` in id order past the in-memory
`scan_id` frontier, keeping only rows whose `last_attempted_at` is NULL or
predates `sweep_started_at`; there is no priority ordering — `topic_score`
gates admission at discovery time. The separate fast-feedback lane is polled
before the ordinary deque, which is equivalent to a front insertion. A row
briefly invisible before its producer transaction commits is retried for a
bounded TTL; a definitive ineligible row or rollback ghost is discarded.

The authoritative (Chinese) statement of the sweep semantics below is
`docs/g2-topic-frontier-loop.md`; this section restates it for script authors.

There is no state machine and no claim lease. Mutual exclusion is
process-local (run one crawl process per database); nothing is written before
network I/O. Outcomes are buffered facts: success clears `last_error_kind` and
stamps `last_success_at`, failure stamps `last_attempted_at` plus an error
kind and increments `consecutive_failures` — failure is completion for the
round, and the row is naturally due again next round. Buffered outcomes flush
as batched `executemany` UPDATEs under count/time caps (with
`synchronous_commit = off` on PostgreSQL), in the same transaction that
advances the persisted completion-watermark cursor in the single-row
`sweep_state` table. Restart rescans from the watermark; re-attempts after a
crash are bounded by one flush window. A round only rolls over through a
barrier (queue drained, no outstanding selection, outcomes flushed).
Stage two dispatches from the FIFO to a single-process threadpool. The routed
script's reserve hook is authoritative because it may replace or disable the
default policy; the coordinator does not apply a global policy peek. A
`RateLimitDeferred` item is released non-durably and atomically appended to the
ordinary FIFO tail. One admission cycle dispatches each queued URL at most
once, waits for every asynchronous result, and sleeps to the earliest retry
only if the whole cycle was rate-limited. Each policy is a group of
`(duration_seconds, capacity)` windows; a positive integer cost is admitted
only when every window has room, then added to all counters atomically.
Document/unknown intent costs 10 and known non-documents cost 1. It does not guarantee
same-apex serial execution or a smooth minimum interval
(`application/crawl_pool.py`, `capture/politeness.py`).

This preserves room for future iterative formulas without forcing the formula into v1 immediately.

## Implementation order (historical, completed)

The originally recommended order below has been delivered: GET/POST baselines
and trial gating landed with the mainline work, frontier consumption heuristics
were superseded by the g2 fast-feedback design
(`docs/g2-fast-feedback-frontier-plan.md`), and transport escalation landed as
g5 (`docs/g5-fetch-escalation-antibot-design.md`).

1. stabilize GET baseline scripts — done
2. stabilize POST baseline script — done
3. complete trial gating and review enforcement — done
4. iterate on frontier consumption heuristics — superseded by g2
5. later refine transport differences and scheduling formulas — transport via g5; scheduling via g2
