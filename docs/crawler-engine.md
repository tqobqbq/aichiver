# Iterative Crawler Engine Framework

## Purpose

This document defines the current v1 crawler-engine framework after the move to a script-driven architecture.

The immediate priority is a clear execution boundary between:
- the main program
- crawler scripts
- shared queue/state tables

## Core execution model

1. The main program receives a URL.
2. The external router file chooses a crawler script.
3. The script crawls and persists its own capture and artifact data through controlled helpers.
4. The script may insert discovered URLs into `crawl_frontier`.
5. The main program records trial state and gate information.
6. Rendering later happens only through `script_render(capture_id)`.
7. The frontier runner can later consume queued URLs and feed them back through the same routed execution path.

The script package is the primary capability boundary. Platform scheduler/frontier features are shared infrastructure that packages may use; they are not intended to replace trusted package-owned crawl policy. Trial packages receive isolated staging contexts until reviewed, while active packages can write formal package-owned state. Trial captures are evidence for review and do not update formal URL success/capture state or formal domain success/failure counters until promotion.

## Main-program responsibilities

The main program should remain thin.

It is responsible for:
- loading the router file
- loading scripts
- providing codebook helpers
- enforcing DDL gating
- keeping auditability
- exposing execution and render APIs
- retaining queue state in `crawl_frontier`
- consuming queued work through a frontier runner

It is not responsible for:
- a separate replay subsystem
- generic parsed-page/link/comment tables as mandatory core structure
- domain-specific table design inside scripts

## Script responsibilities

Each crawler script owns the domain-specific workflow.

Minimum hooks:
- `simulate_schema(workspace_id, script_id)`
- `apply_schema(workspace_id, script_id)`
- `capture_url(workspace_id, script_id, url, **kwargs)`
- `analyze_html(workspace_id, script_id, capture_kind, capture_id)`
- `render_view(capture_id)`

Scripts may:
- crawl with GET or POST
- persist their captures and artifacts
- discover new URLs
- write queue candidates to `crawl_frontier`
- render the stored result later by `capture_id`

## Baseline scripts

### Requests baseline
- no schema modification
- raw response stored directly as artifact
- all `src` and `href` values treated as discovered URLs
- render directly from the stored raw response artifact

### Playwright baseline
- same output contract as requests baseline
- same artifact and discovery behavior
- only the transport differs

### POST baseline
- stores request payload as a POST artifact
- stores response payload as a GET artifact
- uses the same render model as GET scripts for the response side

## Domain and URL model

### Domains
Use two tables:
- `apex_domains`
- `full_domains`

`full_domains` points to `apex_domains` and stores the subdomain string.
For apex hosts, `subdomain = NULL`.

### URLs
Use a single `urls` table.

A URL row is unique by:
- `full_domain_id`
- `scheme_code`
- `method_code`
- `path`

`path` includes query and excludes fragment.

## Capture and artifact model

### GET flow
- one `get_capture`
- one `get_artifact` response payload

### POST flow
- one `post_capture`
- one `post_artifact` request payload
- one `get_artifact` response payload

### Deduplication
Artifacts are deduplicated by `(size, hash)`.
A later capture may reference an already-known artifact instead of storing duplicate bytes again.

## Render model

There is only one render path:
- `script_render(capture_id)`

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

## Queue model

`crawl_frontier` is retained.

It stores:
- discovered `url_id`
- source capture kind/id
- suggested priority
- reason
- render hint
- queue state
- next eligible time

This preserves room for future iterative formulas without forcing the formula into v1 immediately.

## Recommended next implementation order

1. stabilize GET baseline scripts
2. stabilize POST baseline script
3. complete trial gating and review enforcement
4. iterate on frontier consumption heuristics
5. later refine transport differences and scheduling formulas
