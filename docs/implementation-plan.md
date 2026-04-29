# WebArchiver Implementation Plan

## Context

WebArchiver is now a script-driven archival crawler platform with PostgreSQL and persisted artifacts.

The implementation direction is:
- the main program routes a URL using an external Python router file
- a selected crawler script performs crawling and persistence through controlled helpers
- the main program receives `capture_id + kind`
- rendering happens only through `script_render(capture_id)`

Hard-isolated route-package trials are an exception to the trusted execution direction: trial routing and capture run in the restricted worker, and the main program receives only parent-known trial evidence until promotion.

## Confirmed structural decisions

- Project path: `/root/projects/webarchiver`
- Main database: PostgreSQL
- Large artifacts: object-storage-backed files with local fallback for development
- Routing: handled by an external Python router file, not by routing tables
- Scripts: stored in project directories and registered in a minimal `crawler_scripts` table
- DDL safety: new scripts may only simulate DDL until they pass at least 10 successful self-validated trials and then receive human confirmation
- Render model: there is no separate archive replay surface; `script_render` is the only render path and it must work from stored capture/artifact data
- URL model: a single `urls` table with method-aware identity
- Domain model: `apex_domains` + `full_domains`
- Capture model: `get_captures` and `post_captures`
- Artifact model: `get_artifacts` and `post_artifacts`
- Queue model: `crawl_frontier` is retained
- Dictionaries: `scheme_codes`, `request_method_codes`, `content_type_codes`

## Baseline scripts

### Requests baseline
- uses requests/httpx transport
- does not modify schema tables
- stores raw response as GET artifact
- records all HTML `src` and `href` values as discovered URLs
- renders directly from the stored raw response artifact

### Playwright baseline
- uses Playwright transport entrypoint
- does not modify schema tables
- stores raw response as GET artifact
- records all HTML `src` and `href` values as discovered URLs
- renders directly from the stored raw response artifact
- differs from requests baseline only in transport intention

### POST baseline
- stores request payload as POST artifact
- stores response payload as GET artifact
- renders from the stored response artifact
- does not modify schema tables

## Core runtime model

### Main program responsibilities
- load and hot-swap scripts through the external router file
- maintain the controlled script-execution boundary
- maintain global codebooks
- maintain script trial counts and DDL gate logic
- manage queue state in `crawl_frontier`
- consume queued work through a frontier runner
- expose router/domain/frontier/script observability APIs

### Script responsibilities
Scripts own domain-specific behavior:
- simulate schema changes
- apply schema changes when allowed
- crawl URLs directly
- persist their own captures and artifacts using controlled helpers
- discover new URLs and write/update frontier state
- render a stored capture by `capture_id`

## Tables in the current target model

### Domain tables
- `apex_domains`
- `full_domains`

### URL table
- `urls`

### Capture tables
- `get_captures`
- `post_captures`

### Artifact tables
- `get_artifacts`
- `post_artifacts`

### Script tables
- `crawler_scripts`
- `script_trials`

### Queue tables
- `crawl_jobs`
- `crawl_frontier`

### Identity/session tables
- `users`
- `workspaces`
- `workspace_members`
- `plan_limits`
- `access_tokens`
- `browser_sessions`
- `browser_session_events`
- `session_credentials`

## Current implementation order

1. finalize schema and codebooks
2. persist GET capture flow
3. persist POST capture flow
4. wire trial gating helpers
5. fully switch render to capture_id-kind-based lookup
6. provide requests/playwright baseline scripts
7. add frontier consumer loop
8. add generated script workflow and router integration
9. continue strengthening iterative scheduling formulas and observability
