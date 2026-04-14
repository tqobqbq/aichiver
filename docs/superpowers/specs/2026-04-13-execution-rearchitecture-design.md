# WebArchiver Execution Rearchitecture Design

## Goal

Re-architect WebArchiver so that all crawler-side script execution moves out of the FastAPI process into an independent worker execution layer, while route resolution moves from `scripts/router.py` to a database-backed source of truth with a generated router artifact.

The first implementation phase explicitly prioritizes:

- LLM-generated site scripts and structured extraction workflows
- independent worker execution for crawler-side script operations
- DB-backed route registration with generated `scripts/router.py`

This phase explicitly does not prioritize archival replay improvements such as WARC/WACZ or replay fidelity upgrades.

## Scope

This design covers one bounded sub-project:

- all crawler-side script execution paths
- DB-backed route registration
- generated router artifact output
- generated-script workflow integration
- route caching strategy

This design does not include:

- real model-provider integration
- container sandboxing
- durable job queues or brokers
- new execution-history tables
- new generation-history tables
- replay-system redesign

## Confirmed Constraints

The user explicitly confirmed:

- product priority is `LLM-generated site scripts + structured extraction`
- execution should use an independent worker first
- route registration should use `database registration + generated router artifact`
- all crawler-side script execution flows should be covered, not just generated-script flows
- migration should be a one-time cutover, not a fallback-based gradual migration
- `render_view()` is not crawler execution and must remain outside worker execution
- route resolution must not query the database on every request
- only one new table may be added
- the only new table is `script_routes`
- no route-export history table
- no generation-run history table

## Current State Summary

Today the repository has these relevant characteristics:

- URL routing is sourced from [`scripts/router.py`](/root/projects/webarchiver/scripts/router.py)
- route updates are performed by rewriting that file in [`src/webarchiver/router_admin.py`](/root/projects/webarchiver/src/webarchiver/router_admin.py)
- URL capture is executed directly through [`src/webarchiver/script_service.py`](/root/projects/webarchiver/src/webarchiver/script_service.py)
- frontier execution runs direct script execution in [`src/webarchiver/frontier_runner.py`](/root/projects/webarchiver/src/webarchiver/frontier_runner.py)
- generated-script workflow is synchronous and heuristic in [`src/webarchiver/generated_workflow.py`](/root/projects/webarchiver/src/webarchiver/generated_workflow.py) and [`src/webarchiver/ai/providers/claude.py`](/root/projects/webarchiver/src/webarchiver/ai/providers/claude.py)
- render logic is coupled to script execution service, but user viewing and crawler execution are distinct concerns

The current design is flexible, but execution, routing, and generated-script orchestration are still tightly coupled to in-process synchronous control flow.

## Recommended Approach

Use an execution-surface refactor:

- FastAPI becomes a control plane
- crawler-side script execution moves into an independent worker process pool
- route truth moves to a new `script_routes` table
- `scripts/router.py` becomes a generated compatibility/debug artifact
- route resolution runs from an in-memory cache populated from DB-backed active routes
- render stays in-process and outside the worker model

This approach was chosen over a minimal patch because the user explicitly asked for:

- one-time cutover
- all crawler execution paths to move
- DB-backed routing as the new truth source

## Architecture

### Control Plane

The FastAPI app remains responsible for:

- request validation
- workspace and permission checks
- route management APIs
- generated-script orchestration
- initiating crawler execution requests
- serving user-facing render requests

The FastAPI app must no longer directly execute crawler-side script capture logic.

### Worker Execution Plane

An independent worker process pool becomes the execution boundary for crawler actions:

- capture by routed URL
- capture by explicit script
- frontier fetch execution
- script trial batch execution
- schema-apply execution

Each worker process can:

- load the target script module
- execute `capture_url()` or `apply_schema()`
- write to the existing business tables through the current script/runtime behavior

This worker layer does not need a durable DB task queue in phase 1. It may be implemented as an in-process coordinator around a process pool, as long as the actual crawler execution runs in separate worker processes.

### Render Plane

`render_view()` is excluded from worker execution.

Reasoning:

- it is a user-view/read path, not crawler execution
- it operates on already-persisted capture state
- it should remain low-latency and synchronous for user interaction

Render should remain in the main service and continue to use capture metadata to locate the owning script.

### Route Plane

Route truth moves to DB.

New runtime model:

- `script_routes` contains the active route assignments
- each control-plane process loads active routes into memory
- hot-path route resolution uses in-memory lookup before worker submission
- route changes write DB first
- after DB success, caches reload
- after cache reload, `scripts/router.py` is exported from DB state

`scripts/router.py` is no longer read as the runtime source of truth.

## Data Model

### New Table: `script_routes`

Only one new table is introduced.

Suggested columns:

- `id`
- `workspace_id`
- `apex_domain`
- `script_id`
- `status`
- `priority`
- `source`
- `created_by`
- `reviewed_by`
- `reviewed_at`
- `enabled_at`
- `disabled_at`
- `notes_json`

Suggested semantics:

- `status` supports values such as `draft`, `active`, `disabled`, `rolled_back`
- one `(workspace_id, apex_domain)` may have many historical rows
- only one row per `(workspace_id, apex_domain)` may be `active` at a time

Suggested indexes/constraints:

- index on `(workspace_id, apex_domain, status)`
- uniqueness guard for active route per workspace/domain

### No Other Schema Changes

By explicit user instruction:

- no execution-jobs table
- no execution-attempts table
- no generation-runs table
- no router-export history table
- no field additions to other business tables in this phase

Operational consequences of this choice:

- worker execution state is mostly process-local
- long-lived execution history remains limited
- route export history is not persisted
- generation-phase provenance is not persisted

This is acceptable for phase 1 because the goal is architectural cutover, not full execution observability.

## Component Design

### `RouteRepository`

Responsibility:

- read active routes from `script_routes`
- activate/deactivate route records
- fetch current route assignments for APIs

This repository should isolate route-DB access from route-cache logic.

### `RouteCache`

Responsibility:

- hold active route state in memory per process
- support load/reload operations from DB
- serve hot-path route lookup without repeated DB queries

Cache behavior:

- load once at process start
- reload after route changes
- optionally use a short TTL or reload hook for multi-process control-plane freshness

### `RouteResolver`

Responsibility:

- normalize input URL
- derive apex domain
- resolve the target script from in-memory route cache

This replaces `scripts/router.py` as the runtime route source.

### `RouterExportService`

Responsibility:

- read active routes from DB
- generate `scripts/router.py`
- keep the generated file stable and deterministic

This service exists for compatibility, debugging, and operator visibility. It is not the runtime route source.

### `WorkerExecutionService`

Responsibility:

- accept crawler-side execution requests from the control plane
- submit them to worker processes
- return structured results

Operations to support:

- execute explicit capture requests that already include the selected script
- execute capture with explicit script
- execute trial batch item
- execute frontier-selected capture
- execute schema apply

### `RenderService`

Responsibility:

- keep render logic outside worker execution
- load capture rows and owning script
- invoke `render_view(capture_id)` in-process

This can be a new service or a narrowed responsibility split out of the current script execution service.

## Runtime Flows

### Routed Capture

1. API receives URL capture request.
2. Control plane normalizes inputs and resolves the target script from the in-memory route cache.
3. Control plane delegates an explicit script execution request to `WorkerExecutionService`.
4. Worker loads the script module.
5. Worker calls `capture_url(...)`.
6. Existing script logic writes captures/artifacts/trials/frontier state as needed.
7. Worker returns `capture_id`, `capture_kind`, `script_id`, and `script_path`.

### Explicit Script Trial Batch

1. API receives `script_id + urls`.
2. Control plane submits each URL to worker execution with explicit script selection.
3. Worker loads that script and runs capture.
4. Existing tables continue to store `script_trials` and captures.
5. API returns per-URL results plus summary.

Batch semantics:

- one URL failure must not abort the whole batch
- final response must include both successes and failures

### Frontier Execution

1. `FrontierRunner` selects the next eligible item from `crawl_frontier`.
2. It resolves the route in the control plane using the in-memory route cache.
3. It delegates explicit script execution to `WorkerExecutionService`.
4. Existing frontier and domain-state logic updates success/failure/cooldown using current tables.

`FrontierRunner` remains responsible for selection policy, but not direct crawler execution.

### Schema Apply

1. API requests DDL enable/apply.
2. Control plane verifies existing gating conditions.
3. Worker executes `apply_schema(...)`.
4. Result is returned synchronously.

### Render

1. User requests capture render.
2. Main service loads the capture and owning script.
3. Main service invokes `render_view(capture_id)` directly.
4. Response is returned synchronously.

Render does not use route resolution and does not use worker execution.

### Route Update

Required order:

1. write the new route state to `script_routes`
2. after DB success, reload route cache in the current process
3. then export `scripts/router.py`

This ordering prevents the cache from becoming the truth source.

Rejected ordering:

- update in-memory routes first
- write DB later

Reason it is rejected:

- multiple processes would diverge
- DB write failure would leave inconsistent effective routing
- process restarts would lose route truth

## API Design

### Existing APIs To Preserve Shape Where Possible

The external request shape should change as little as practical for:

- [`src/webarchiver/api/routes_generated_scripts.py`](/root/projects/webarchiver/src/webarchiver/api/routes_generated_scripts.py)
- [`src/webarchiver/api/routes_scripts.py`](/root/projects/webarchiver/src/webarchiver/api/routes_scripts.py)
- [`src/webarchiver/api/routes_frontier.py`](/root/projects/webarchiver/src/webarchiver/api/routes_frontier.py)
- [`src/webarchiver/api/routes_captures.py`](/root/projects/webarchiver/src/webarchiver/api/routes_captures.py)

The implementation behind those routes changes to use worker execution.

### Router APIs

`GET /api/router`

- returns DB-backed active routes

`GET /api/router/preview/{apex_domain}`

- returns the currently effective DB-backed route for a domain

`POST /api/router/register`

- creates a route row in `script_routes`
- does not directly rewrite `scripts/router.py`

`POST /api/router/activate`

- marks the target route active
- disables any prior active route for the same workspace/domain
- reloads routes
- exports `scripts/router.py`

`POST /api/router/export`

- regenerates `scripts/router.py` from active DB routes

### Capture APIs

Capture endpoints should continue to return direct results where feasible because there is no durable job table in phase 1.

This implies:

- capture endpoints remain mostly synchronous from the API consumer's perspective
- worker execution is an internal boundary, not yet a public async-job model

## Error Handling

### Capture Failure

If worker execution fails before script execution begins:

- no capture result is returned
- API returns failure

If the script has already written partial or complete state before failure:

- written capture/artifact/trial rows may remain
- API still returns failure

This phase does not attempt global transaction orchestration across process boundaries.

### Worker Failure

If a worker process crashes:

- the current request fails
- the pool replaces the failed process

### Timeout Rules

All worker-side crawler operations require explicit timeout handling:

- routed capture timeout
- explicit-script capture timeout
- trial-batch item timeout
- schema-apply timeout

Timeout result:

- operation marked failed to caller
- frontier path applies existing retry/backoff logic

### Route Export Failure

If DB write succeeds but `scripts/router.py` export fails:

- route remains valid in DB/caches
- API reports partial failure
- runtime behavior still follows DB-backed route cache

This is acceptable because `router.py` is not the runtime truth source.

## Testing Strategy

### Unit Tests

Add tests for:

- active-route selection from `script_routes`
- route-cache load and reload behavior
- route resolution from cached state
- router export generation
- worker execution delegation wrapper behavior

### Service Tests

Add tests for:

- [`src/webarchiver/service.py`](/root/projects/webarchiver/src/webarchiver/service.py) delegating crawler execution to worker service
- [`src/webarchiver/frontier_runner.py`](/root/projects/webarchiver/src/webarchiver/frontier_runner.py) using worker execution instead of direct script execution
- render remaining outside worker execution

### API Tests

Add tests for:

- router registration/activation/export APIs
- generated-script creation followed by worker-based trial execution
- script trial-batch API using worker execution
- frontier run-next using worker execution

### End-to-End Acceptance

Minimum acceptance scenarios:

1. create DB-backed route, export router artifact, capture routed URL, and confirm correct script execution
2. generate/register a script, trial-run sample URLs, and confirm `script_trials` plus captures are written
3. execute `frontier run-next` and confirm worker-based capture succeeds
4. render an existing capture and confirm render stays in the main service path

## Non-Goals

This design explicitly excludes:

- real external model-provider integration
- container-per-task sandboxing
- durable task queues
- brokers
- execution-history schema
- generation-history schema
- replay fidelity redesign
- WARC/WACZ export work

## Risks

### Limited Execution Observability

Because there is no execution-jobs table, mid-flight and historical worker visibility remains limited.

Mitigation:

- keep worker API responses structured
- keep failure reporting explicit
- use current business tables and logs for first-phase debugging

### Worker/Cache Consistency

Multiple control-plane processes may have slightly different route-cache freshness for a brief window.

Mitigation:

- explicit reload after route changes
- optional short TTL
- DB remains the only source of truth

### One-Time Cutover Risk

Because there is no legacy fallback path, regression risk is concentrated in the cutover.

Mitigation:

- preserve existing API shapes where possible
- keep baseline script interfaces unchanged
- add integration tests around all major execution entry points

## Why This Design Fits Phase 1

This design is intentionally narrow:

- only one new table
- no durable queue platform
- no schema sprawl
- no replay-scope creep

At the same time, it performs the real architectural cutover the repository needs:

- crawler execution leaves the API process
- route truth leaves `router.py`
- render stays separate from crawling
- generated-script workflows gain a viable path to later model-backed specialization

This is the smallest design that still honestly satisfies the user’s confirmed direction.
