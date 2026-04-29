# Script Authoring Guide

## Purpose

This guide explains how to write crawler scripts for the current WebArchiver architecture.

The trusted and legacy design is script-driven:
- the main program routes a URL to a script
- the script performs crawling and persistence
- the script returns `capture_id + kind`
- rendering is done through `script_render(capture_id)`

Hard-isolated route-package trials differ at the trust boundary: the worker runs the trial router and capture script with restricted trial database credentials, while the main program receives only trial evidence until promotion.

## Minimum script hooks

Every crawler script should expose:
- `simulate_schema(workspace_id, script_id)`
- `apply_schema(workspace_id, script_id)`
- `capture_url(workspace_id, script_id, url, **kwargs)`
- `analyze_html(workspace_id, script_id, capture_kind, capture_id)`
- `render_view(capture_id)`

## DDL rules

Scripts do not get immediate real DDL access.

Expected behavior:
- `simulate_schema()` always works in trial mode
- `apply_schema()` must check the gate state
- real DDL is only allowed after:
  - 10 successful self-validated trials
  - human review metadata exists

Use the controlled helpers instead of writing your own gate logic.

## ScriptContext

Prefer using `ScriptContext` instead of wiring helpers manually.

`ScriptContext` gives scripts access to:
- script metadata
- trial recording
- DDL gate status
- codebooks
- domain/url upsert helpers
- GET artifact persistence
- POST artifact persistence

During route-package trial execution, new `SessionLocal()` sessions created by trial router or capture code inherit the trial schema binding when hard trial DB role isolation is enabled. The trial search path does not fall back to `public`; if a script needs a table during trial, that table must be created or cloned into the trial schema. Platform SQLAlchemy execution also rejects explicit `public.*` writes while trial is bound. This prevents normal script-helper output from silently becoming formal archive state, but it is not a substitute for a separate hostile-code sandbox.

## Trial Versus Trusted Package Capability

Trial package code may run real capture logic before review, but operators can enable a restricted PostgreSQL role for trial execution. In that mode, database writes made through project helpers and `SessionLocal()` land in the assigned trial schema instead of formal production tables.

Reviewed and promoted packages keep the normal trusted execution path. The design intentionally keeps script capability broad after review so the platform remains a small routing and governance kernel. In other words, reviewed and promoted packages can use the trusted path instead of trial database role isolation.

External network policy matters because network egress is not restricted by this mode. A script that opens sockets can still reach the network unless the deployment adds an external network policy.

## Baseline patterns

### GET-style script
Use the GET baseline when:
- the URL is fetched normally with GET
- raw response is the primary artifact
- HTML `src` and `href` links should be discovered into `crawl_frontier`

### POST-style script
Use the POST baseline when:
- the request payload matters
- request bytes must be stored in `post_artifacts`
- response bytes must be stored in `get_artifacts`

### Example script
`example_com.py` now follows the same baseline inheritance pattern and is a good reference for a domain-specific GET script.

## Baseline script generator

A simple template generator exists in:
- `src/webarchiver/script_templates.py`

It can generate a new script skeleton that:
- inherits from `BaselineCrawlerScript`
- binds a transport function
- wires the standard hook exports

## Render rules

`render_view(capture_id)` must:
- use stored data only
- not fetch the live web
- attempt to resemble the original page
- label session-reuse captures clearly when relevant

## Artifact rules

### GET capture
- one `get_capture`
- one `get_artifact`

### POST capture
- one `post_capture`
- one `post_artifact` for request payload
- one `get_artifact` for response payload

Artifacts are reusable by `(size, hash)`.

## Discovery rules for baseline scripts

Baseline scripts currently treat all HTML:
- `href`
- `src`

as discovered URLs and push them into `crawl_frontier`.

## AI-generated script guidance

When generating scripts with AI, prefer:
- `ScriptContext`
- baseline class inheritance where possible
- compact render logic
- explicit capture kind semantics
- clear trial validation output

Avoid:
- direct unconstrained SQL for DDL
- live network fetches in render
- inventing new persistence rules outside helpers unless necessary
