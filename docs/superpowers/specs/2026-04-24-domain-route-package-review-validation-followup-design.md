# Domain Route Package Review Validation Follow-up Design

## Goal

Tighten `review_package()` so it acts as a minimal readiness check for a route package folder before moving a package from `draft` to `reviewed`, and clean up the accidentally committed `scripts/1/__pycache__/*.pyc` files.

## Scope

This follow-up change covers two small items:

1. remove the tracked `.pyc` files under `scripts/1/__pycache__/`
2. add review-time validation to `RoutePackageService.review_package()`

This change explicitly does **not** include:

- validating every script that the router may return
- requiring `route_url(...)` to return a non-empty path for a sample URL
- activate-time revalidation
- runtime health monitoring
- new error classes or API shapes

## Review Validation Rules

Before a package can move from `draft` to `reviewed`, `review_package()` should validate:

- `scripts/{folder_id}/` exists
- `scripts/{folder_id}/router.py` exists
- `router.py` can be loaded via `load_script_module(...)`
- the loaded module has a `route_url` attribute
- `route_url` is callable

Confirmed behavior:

- if `route_url(...)` returns `None` for some URL, review still passes
- review checks interface validity, not route coverage completeness

## Error Handling

Keep using the existing `RoutePackageServiceError`.

Use explicit error messages for the main failure modes:

- `route package folder does not exist: scripts/{folder_id}`
- `route package router does not exist: scripts/{folder_id}/router.py`
- `route package router failed to load: ...`
- `route package router is missing callable route_url`

## API Impact

`POST /api/route-packages/{id}/review` keeps the same request and response shape.

This is a service-layer behavior upgrade only:

- same endpoint
- same request body
- same success payload
- failure now occurs earlier when the folder/router contract is invalid

## Testing Strategy

Add focused service tests only for the filesystem validation behavior:

- review succeeds when folder exists, router exists, router loads, and `route_url` is callable
- review fails when folder is missing
- review fails when router.py is missing
- review fails when `route_url` is missing or not callable

API tests should stay thin and continue asserting delegation only.

Also remove the tracked `.pyc` files from git.

## Completion Standard

This follow-up is complete when:

- `scripts/1/__pycache__/*.pyc` are no longer tracked
- `review_package()` validates the minimal folder/router contract before setting status to `reviewed`
- review errors are explicit and operator-readable
- existing API shape remains unchanged
