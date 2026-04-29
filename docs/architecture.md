# Architecture

## High-level shape

WebArchiver is now a script-driven crawler platform.

The main runtime surfaces are:
- FastAPI application
- PostgreSQL
- artifact storage
- browser extension client

The trusted and legacy execution model is:
- the main program routes a URL using an external Python router file
- a selected crawler script performs crawling and persistence
- the main program receives `capture_id + kind`
- rendering happens only through `script_render(capture_id)`

Hard-isolated route-package trials are the exception: trial router and capture code run in the restricted worker, and the main program receives only parent-known trial evidence until review and promotion.

## Script-first direction

WebArchiver uses a script-first + trust-promotion architecture.

### Platform kernel

The platform kernel owns entrypoints, package registration, execution context, artifact/database/session/audit infrastructure, active-version selection, rollback metadata, trial quota enforcement, and observability.

The kernel should stay small. It decides which package receives a URL, provides shared infrastructure, records lifecycle evidence, and exposes review controls. It should not absorb domain-specific crawl policy that belongs in trusted packages.

### Script package

A Script package is the authoritative domain execution unit. A trusted package may own routing, capture, Playwright behavior, schema creation, domain-specific persistence, frontier policy, render logic, templates, and package-local tests.

Unconfirmed AI-generated packages run as trial packages. Trial output is written to isolated trial schemas, and trial runs record artifact namespace metadata for storage-path isolation work. The trial execution search path is fail-closed to the trial schema, with script-writable platform tables cloned there instead of falling back to `public`; platform SQLAlchemy execution also blocks explicit `public.*` writes during trial. Promotion defaults to `promote_all`, turning the trial schema into a trusted package schema and releasing URLs blocked by `blocked_trial_quota`.

Trial route-package capture can run through a worker subprocess. With trial DB role isolation enabled, the control plane claims quota, prepares the trial schema, and passes only parent-known package metadata plus a package-local script whitelist to the worker. The worker process receives the trial database URL as its project database URL, then resolves the package router and capture script inside that restricted process. Script-internal `SessionLocal()` calls therefore use the restricted trial role and trial schema search path. After review and promotion, trusted active packages keep the normal database role and broad script-first capability.

## Main components

### Main program
Handles:
- local password login
- workspace-aware APIs
- script routing through the external router file
- script loading / hot swapping
- codebook management for scheme, method, and content type integers
- script trial tracking and DDL gating
- crawl queue state in `crawl_frontier`
- queue consumption through a frontier runner

### Crawler scripts
Each script owns domain-specific behavior:
- simulate schema changes
- apply schema changes when allowed
- fetch URLs directly
- persist captures and artifacts using controlled helpers
- discover new URLs and push candidates into `crawl_frontier`
- render a stored capture by `capture_id`

### Baseline scripts
Two GET baseline scripts exist and intentionally share almost all behavior:
- requests baseline
- playwright baseline

Shared behavior:
- no schema modification
- raw response stored as artifact
- all `src` and `href` values treated as discovered URLs
- rendering from raw response artifact

Difference:
- only the transport used to obtain raw response

There is also a POST baseline script that:
- stores request payload as a POST artifact
- stores response payload as a GET artifact
- uses the same `script_render(capture_id)` model for response rendering

### Database
Stores:
- identity and workspace state
- apex/full-domain state
- unified URL identities
- GET/POST captures
- GET/POST artifacts
- crawler script metadata and trial records
- queue state
- audit records
- browser/session state

### Artifact storage
Stores persisted raw bytes.

Artifact reuse is keyed by `(size, hash)`.

There are two artifact classes:
- GET artifacts for response payloads
- POST artifacts for request payloads

## Routing model

Routing is not stored in a database table.
Instead:
- the external router file maps URLs to scripts
- v1 starts domain-first
- fallback routes may point to baseline scripts

## Render model

There is only one render path:
- `script_render(capture_id)`

Rules:
- it must use stored capture/artifact data only
- it should resemble the original page as much as practical
- it must not fetch live network data

## DDL safety model

New scripts are not allowed to execute real DDL immediately.

The rule is:
- scripts start in simulate mode
- they must accumulate at least 10 successful self-validated trials
- they must also have human review metadata recorded
- only then may real DDL be enabled

This gate is enforced through controlled helpers.
