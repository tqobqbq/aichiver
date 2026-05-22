# Generated Crawler Automation Plan Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a read-only generated crawler automation plan endpoint that maps deployment readiness into schedule, sensor, run-key, and cursor planning metadata without executing crawlers.

**Architecture:** Reuse `GeneratedScriptRunService.generated_crawler_deployment_profile()` as the only data source, then derive bounded advisory candidates from its compact `script_profiles`. Keep the route beside the existing generated-script scorecard/profile endpoints and document that this is not a schedule runtime, sensor daemon, cursor store, or run launcher.

**Tech Stack:** Python, FastAPI, SQLAlchemy session queries through existing service methods, pytest unit tests, Markdown docs.

---

### Task 1: Service Contract

**Files:**
- Modify: `tests/unit/test_generated_script_runs.py`
- Modify: `src/webarchiver/application/generated_runs.py`

- [ ] **Step 1: Write the failing test**

Add `test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads()` with active, trial-ready, repair, and disabled scripts. Assert the response profile is `dagster-inspired-generated-crawler-automation-plan-v1`, active scripts produce schedule candidates, ready trial scripts produce sensor candidates, repair scripts produce repair candidates, disabled scripts are skipped, advisory run keys are stable and raw URLs/script paths do not appear.

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_generated_script_runs.py::test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads -q`

Expected: FAIL because `GeneratedScriptRunService.generated_crawler_automation_plan` does not exist.

- [ ] **Step 3: Write minimal implementation**

Add a service method that calls `generated_crawler_deployment_profile()`, derives bounded candidate lists from `script_profiles`, counts automation statuses, and returns compact limitations. Add small helpers for advisory run keys and candidate derivation.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_generated_script_runs.py::test_generated_crawler_automation_plan_derives_schedule_sensor_and_repair_candidates_without_raw_payloads -q`

Expected: PASS.

### Task 2: API Route

**Files:**
- Modify: `tests/unit/test_generated_scripts_api.py`
- Modify: `tests/unit/test_app_route_mounts.py`
- Modify: `src/webarchiver/api/routes_generated_scripts.py`

- [ ] **Step 1: Write failing route tests**

Add a route callable assertion, a bounded-limit forwarding test for `list_generated_crawler_automation_plan()`, and an app route mount assertion for `/api/generated-scripts/automation-plan`.

- [ ] **Step 2: Run route tests to verify they fail**

Run: `pytest tests/unit/test_generated_scripts_api.py::test_generated_crawler_automation_plan_route_uses_bounded_limit tests/unit/test_app_route_mounts.py::test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard -q`

Expected: FAIL because the route function and path do not exist.

- [ ] **Step 3: Add route**

Add `@router.get("/automation-plan")` and delegate to `run_service.generated_crawler_automation_plan(db, limit=_bounded_limit(limit))`.

- [ ] **Step 4: Run route tests to verify they pass**

Run: `pytest tests/unit/test_generated_scripts_api.py::test_generated_crawler_automation_plan_route_uses_bounded_limit tests/unit/test_app_route_mounts.py::test_app_routes_include_router_domains_frontier_generated_executions_overview_and_review_dashboard -q`

Expected: PASS.

### Task 3: Documentation

**Files:**
- Modify: `tests/unit/test_documentation_baseline.py`
- Modify: `docs/schema.md`
- Modify: `docs/architecture.md`
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/external-project-research/dagster/README.md`
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`

- [ ] **Step 1: Write failing documentation assertions**

Add assertions for `GET /api/generated-scripts/automation-plan`, `dagster-inspired-generated-crawler-automation-plan-v1`, `run_key_policy`, `cursor_plan`, `not_sensor_daemon`, `not_persistent_cursor_store`, and the new service/API tests.

- [ ] **Step 2: Run documentation tests to verify they fail**

Run: `pytest tests/unit/test_documentation_baseline.py::test_schema_doc_documents_generated_script_run_audit_table tests/unit/test_documentation_baseline.py::test_external_research_decision_doc_records_5_1_to_5_8_completion_audit tests/unit/test_documentation_baseline.py::test_architecture_documents_capture_topic_relevance_metadata tests/unit/test_documentation_baseline.py::test_second_wave_external_project_notes_record_borrowable_lessons -q`

Expected: FAIL because the docs do not mention the automation plan.

- [ ] **Step 3: Update docs**

Document that the endpoint is a compact advisory plan derived from deployment readiness and informed by Dagster schedules, sensors, run keys, and cursors. State that it does not execute runs, persist cursors, auto-promote scripts, or return raw URLs/source.

- [ ] **Step 4: Run documentation tests to verify they pass**

Run the same documentation pytest command.

Expected: PASS.

### Task 4: Final Verification

**Files:**
- Verify all modified generated-script unit tests and docs tests.

- [ ] **Step 1: Run focused verification**

Run the service, route, mount, and docs tests touched by this implementation.

- [ ] **Step 2: Run broader generated-script verification**

Run: `pytest tests/unit/test_generated_script_runs.py tests/unit/test_generated_scripts_api.py tests/unit/test_app_route_mounts.py tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py -q`

Expected: PASS.
