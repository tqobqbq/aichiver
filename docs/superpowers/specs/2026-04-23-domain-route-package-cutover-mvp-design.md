# Domain Route Package Runtime Cutover MVP Design

## Goal

Replace the current `scripts/router.py` domain-to-script mapping with a governed, database-backed route package system where each apex domain maps to a numbered script folder containing a sub-router and capture scripts. The mapping is loaded into memory at startup and used as the primary route-resolution source for configured domains.

## Scope

This design covers one bounded sub-project:

- a single `domain_route_packages` table mapping apex domains to script folder IDs
- a governed lifecycle for each row: draft, reviewed, active, disabled
- an in-memory dictionary built from active rows at startup or on reload
- a runtime cutover so `ScriptExecutionService.execute_url()` uses the in-memory mapping first
- a sub-router convention inside each numbered script folder

This design explicitly does **not** include:

- rule-level path matching inside the database
- a `RouteSpecRule` table or per-rule validation
- frontier, extraction, or render spec families
- a compiler or IR bundle system
- a new operator UI or dashboard

## Architecture

### Single table: `domain_route_packages`

One row per apex domain route package version.

Fields:

- `id` — primary key
- `apex_domain_id` — foreign key to `apex_domains.id`
- `folder_id` — integer identifying the script folder
- `status` — one of: `draft`, `reviewed`, `active`, `disabled`
- `version` — incremented per new package for the same domain
- `reviewed_at` — timestamp
- `review_note` — optional text
- `enabled_at` — timestamp
- `disabled_at` — timestamp
- `created_at` — timestamp

Constraints:

- at most one row with `status=active` per `apex_domain_id`
- `folder_id` corresponds to a real directory at `/scripts/{folder_id}/`

### Script folder convention

Each numbered folder under `scripts/` contains:

- `router.py` — receives a URL, returns the path of the script that should handle it
- one or more capture/execution scripts that `router.py` dispatches to

Example:

```
scripts/
  1/
    router.py
    capture_article.py
    capture_index.py
  2/
    router.py
    capture_search.py
```

### In-memory domain map

At startup or on explicit reload:

1. query all rows where `status=active`
2. build `dict[int, int]` mapping `apex_domain_id -> folder_id`
3. store in a module-level or service-level cache

This map is the runtime route-resolution source. No per-request database query.

### Runtime resolution flow

1. `ScriptExecutionService.execute_url(db, url)` receives a request
2. extract apex domain from URL, look up `apex_domain_id` from database or cache
3. check in-memory map for that `apex_domain_id`
4. if found:
   - load `/scripts/{folder_id}/router.py`
   - call its `route_url(url)` to get the target script path
   - load and execute that script
5. if not found:
   - fall back to the existing `scripts/router.py` legacy path

### Governance

Each row in `domain_route_packages` is a governed artifact:

- `draft` — can be created and edited
- `reviewed` — structurally validated and approved
- `active` — loaded into the in-memory map at next reload
- `disabled` — previously active, now deactivated

Activation switches the active pointer for that apex domain from the old row to the new row. Rollback switches it back.

Review validates:

- `folder_id` corresponds to an existing directory
- the directory contains a `router.py`
- `router.py` is loadable and has a callable `route_url`

## Testing Strategy

Required test coverage:

- table schema and constraint tests
- in-memory map built from active rows
- map returns `None` for unconfigured domains
- runtime resolution uses in-memory map for configured domains
- runtime resolution falls back to legacy router for unconfigured domains
- activation deactivates prior active row for same domain
- rollback reactivates a previous reviewed row
- review validation checks folder existence and router.py presence

## Completion Standard

This MVP is complete when:

- `domain_route_packages` table exists with the governed lifecycle
- `ScriptExecutionService.execute_url()` uses the in-memory map first
- unconfigured domains still work through the legacy router
- activation and rollback work at the row level
- the system loads the active map at startup
