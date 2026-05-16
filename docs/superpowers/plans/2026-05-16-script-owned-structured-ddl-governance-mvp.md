# Script-Owned Structured DDL Governance MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Start 5.6 by adding a pure governance core for script-owned structured tables without executing DDL or changing database schema.

**Architecture:** `src/webarchiver/structured_tables.py` owns table spec validation, DDL simulation, row-level lineage metadata, and trial/public DDL gate decisions. It composes with the existing script DDL gate (`GovernanceService.can_enable_ddl`) and trial schema isolation rather than replacing them.

**Tech Stack:** Python dataclasses, existing SQL identifier guard, pytest unit tests.

---

## Implemented Scope

- [x] Added `StructuredTableSpec` and `StructuredColumnSpec` for script-owned table declarations.
- [x] Added validation for safe table/column identifiers, positive owner script id, non-empty script/schema versions, duplicate columns, reserved platform metadata columns, and a small allowed type set.
- [x] Added `simulate_structured_table_ddl()` that returns `CREATE TABLE` and table comment SQL strings but marks `executes_ddl=False`.
- [x] Added platform row metadata columns for source URL, capture identity, script id/version, table schema version, run id, ingestion time, and lineage JSON.
- [x] Added `build_lineage_metadata()` for row-level metadata a script/runtime can attach to structured rows.
- [x] Added `decide_ddl_gate()` for simulate/trial/public decisions:
  - simulate is always non-executing.
  - trial DDL is only allowed against an explicit isolated trial schema.
  - public DDL is allowed only when the existing script DDL gate is satisfied and a `review` or `re_review` event is present.
- [x] Added structured table placement governance:
  - active/compatibility query tables use `public` via `public_compat` placement.
  - package/version-owned tables use the promoted route package schema via `package_version` placement.
  - promoted package schema names follow the existing route package convention: `pkg_<package_id>_v<package_version>`.
  - `decide_ddl_gate()` remains backwards compatible by defaulting to `public_compat` when no placement context is supplied.
  - gate audit payloads now include placement evidence such as placement mode, target schema, package id/version, and promoted schema name.
- [x] Wired `decide_ddl_gate()` behind `GovernanceService.decide_structured_table_ddl()` so callers use the real `can_enable_ddl()` result plus explicit placement and review evidence.
- [x] Added focused unit coverage in `tests/unit/test_structured_table_governance.py`.

## Key Decisions

- The first 5.6 slice is pure logic. It deliberately does not execute SQL, add migrations, or modify `src/webarchiver/db/models.py`.
- Structured table ownership is bound to `owner_script_id`, `owner_script_version`, and `schema_version` in both simulation output and row metadata.
- Metadata column names are reserved with a `_wa_` prefix so site-specific fields cannot shadow platform lineage.
- Review is modeled as an appendable event type (`review` or `re_review`) in the gate decision audit payload. The module does not persist events yet.
- Trial support assumes existing trial staging/search-path isolation remains the hard boundary. This module only decides the target schema and audit facts.
- User decision: public script-owned table placement uses `public` plus promoted package schemas. Active compatibility/query tables may live in `public`; package/version-owned tables should use the promoted package schema. A separate governed schema namespace is not the current default.
- The placement resolver is pure logic only. It does not call `RoutePackageTrialStaging`, alter schemas, or create public compatibility views/tables.
- For this slice, `package_version` placement requires explicit positive package id/version. A caller may pass an already-known promoted schema name, but it is still SQL-identifier validated and recorded as the promoted schema evidence.

## Unresolved Questions

- What object will persist structured table specs and review/re-review events: a new table, route package manifest metadata, or generated run evidence?
- Which runtime helper should scripts call to emit structured rows once persistence is implemented?
- Should metadata columns be physically present on every site-owned table, or should row lineage be stored in a sidecar lineage table keyed by table and row id?
- How should accepted trial structured rows move forward: carry all rows with the schema, carry selected rows only, or re-run extraction into the public table?
- Which structured tables qualify as `public_compat` versus `package_version` is still a caller/operator contract. The governance core can resolve and audit the requested placement, but it does not infer intent from table names yet.
- If public compatibility tables are eventually backed by views over promoted package schemas, the view refresh/activation lifecycle still needs a separate design.

## Next Steps

- [x] Wire `decide_ddl_gate()` behind `GovernanceService` so callers pass the real `can_enable_ddl()` result.
- [ ] Add persistence for table specs, DDL simulations, gate decisions, and review/re-review events after confirming the storage model.
- [ ] Add runtime write helpers that require `build_lineage_metadata()` output for every structured row.
- [x] Encode the `public` plus promoted package schema placement rule before adding migrations.
- [ ] Add API/operator review endpoints only after the event storage contract is settled.
- [ ] Decide where callers obtain the package id/version placement context during package activation and active capture execution.
- [ ] Decide whether `public_compat` should later require an explicit compatibility-table review event separate from package-version table review.
