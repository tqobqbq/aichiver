# Generated Crawler Automation Request Ledger Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a durable generated crawler automation request ledger that records automation-plan candidates by run key without launching crawler execution.

**Architecture:** Reuse `GeneratedScriptRunService.generated_crawler_automation_plan()` as the input. Persist one compact row per actionable candidate in `generated_crawler_automation_requests`, uniquely keyed by `run_key`, and return inserted/already-recorded counts so repeated calls are idempotent. Keep this as a request ledger, not a scheduler daemon, worker runtime, cursor store, or crawler executor.

**Tech Stack:** Python, FastAPI, SQLAlchemy ORM models and Alembic migration metadata, pytest unit tests, Markdown docs.

---

### Task 1: Data Model

**Files:**
- Modify: `src/webarchiver/db/models.py`
- Add: `migrations/versions/0041_add_generated_crawler_automation_requests.py`
- Modify: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write failing metadata tests**

Add tests asserting `generated_crawler_automation_requests` is registered, has columns `run_key`, `script_id`, `latest_run_id`, `automation_kind`, `automation_status`, `deployment_status`, `trigger`, `request_status`, `requested_at`, `request_json`, and has unique constraint `uq_generated_crawler_automation_requests_run_key` plus status/kind indexes.

- [ ] **Step 2: Run metadata tests**

Run: `pytest tests/unit/test_db_models.py::test_generated_crawler_automation_request_table_columns_and_indexes tests/unit/test_db_models.py::test_generated_crawler_automation_request_migration_metadata -q`

Expected: FAIL because table and migration do not exist.

- [ ] **Step 3: Add model and migration**

Create the ORM model and migration table with compact fields only. Do not store raw URLs, script paths, script source, raw validation payloads, prompts, or completions.

- [ ] **Step 4: Rerun metadata tests**

Expected: PASS.

### Task 2: Service And Route

**Files:**
- Modify: `src/webarchiver/application/generated_runs.py`
- Modify: `src/webarchiver/api/routes_generated_scripts.py`
- Modify: `tests/unit/test_generated_script_runs.py`
- Modify: `tests/unit/test_generated_scripts_api.py`
- Modify: `tests/unit/test_app_route_mounts.py`

- [ ] **Step 1: Write failing service/API tests**

Add a fake DB test proving `record_generated_crawler_automation_requests()` records schedule/sensor/repair candidates, returns inserted vs already-recorded counts on repeat run keys, and does not expose raw payloads. Add route and mount assertions for `POST /api/generated-scripts/automation-requests`.

- [ ] **Step 2: Run service/API tests**

Run: `pytest tests/unit/test_generated_script_runs.py::test_record_generated_crawler_automation_requests_dedupes_by_run_key_without_launching_runs tests/unit/test_generated_scripts_api.py::test_generated_crawler_automation_requests_route_records_bounded_plan tests/unit/test_app_route_mounts.py::test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard -q`

Expected: FAIL because service and route are missing.

- [ ] **Step 3: Implement service and route**

Add service method that gets the current automation plan, iterates actionable candidates, checks existing rows by run key, inserts missing compact rows, commits when available, and returns `temporal-inspired-generated-crawler-automation-request-ledger-v1` with limitations.

- [ ] **Step 4: Rerun service/API tests**

Expected: PASS.

### Task 3: Documentation

**Files:**
- Modify: `tests/unit/test_documentation_baseline.py`
- Modify: `docs/schema.md`
- Modify: `docs/architecture.md`
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/external-project-research/temporal/README.md`
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`

- [ ] **Step 1: Add failing doc assertions**

Assert docs mention `POST /api/generated-scripts/automation-requests`, `temporal-inspired-generated-crawler-automation-request-ledger-v1`, `uq_generated_crawler_automation_requests_run_key`, `not_workflow_runtime`, `not_schedule_daemon`, `not_crawler_execution`, and the new tests.

- [ ] **Step 2: Run documentation tests**

Run selected documentation baseline tests that cover schema, architecture, external research, and decisions.

- [ ] **Step 3: Update docs**

Document the Temporal mapping: schedule/workflow identity and reuse/conflict policy inform a run-key ledger, but WebArchiver still does not run workflows, launch crawlers, or persist full workflow history.

- [ ] **Step 4: Rerun docs tests**

Expected: PASS.

### Task 4: Final Verification

- [ ] **Step 1: Run focused verification**

Run all tests added in this plan.

- [ ] **Step 2: Run broader verification**

Run: `pytest tests/unit/test_generated_script_runs.py tests/unit/test_generated_scripts_api.py tests/unit/test_app_route_mounts.py tests/unit/test_db_models.py tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py -q`

Expected: PASS.
