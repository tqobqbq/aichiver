# Domain Route Package Full-Stack End-to-End Test Design

## Goal

Add a true end-to-end test that proves the full Domain Route Package path works from HTTP API creation/review/activation through automatic registry reload, route resolution, folder router dispatch, and real capture script execution.

## Scope

This test covers one minimal happy path:

1. create a route package via HTTP API
2. review it via HTTP API
3. activate it via HTTP API
4. confirm activation triggers automatic registry reload
5. call `ScriptExecutionService.execute_url()`
6. resolve through the active route package folder
7. load `scripts/{folder_id}/router.py`
8. dispatch into a real capture script in that folder
9. return the capture result from that script

This change explicitly does **not** include:

- real external network requests
- artifact persistence assertions
- multiple path matrices
- rollback or failure-path end-to-end coverage
- multi-process synchronization tests

## Test Strategy

The end-to-end test should use a dedicated test route package folder with:

- a real `router.py`
- a real capture script module
- a deterministic `capture_url(...)` implementation that returns a stable in-memory result

The important property is that the router and capture script are truly imported and executed, while their side effects stay local and deterministic.

## Data Flow Under Test

1. HTTP `POST /api/route-packages` creates a draft row
2. HTTP `POST /api/route-packages/{id}/review` validates the folder/router and marks it reviewed
3. HTTP `POST /api/route-packages/{id}/activate` marks it active and auto-reloads the registry
4. `ScriptExecutionService.execute_url()` uses the refreshed registry
5. `scripts/{folder_id}/router.py` chooses the capture script path
6. the capture script's `capture_url(...)` runs and returns the final result

## Test Fixture Shape

Use a minimal test-only folder under `scripts/` with:

- `router.py` dispatching one URL pattern to one test capture script
- a capture script whose `capture_url(...)` returns a deterministic dict such as:
  - `{"capture_kind": "get", "capture_id": 999}`

This keeps the route path realistic without introducing flaky network or storage dependencies.

## Completion Standard

This follow-up is complete when one end-to-end test proves that:

- API activation updates the DB row
- automatic reload refreshes the registry
- `execute_url()` goes through the route package path, not legacy router fallback
- the folder router is loaded and used
- the real capture script module is loaded and executed
- the returned execution result matches the deterministic capture script output
