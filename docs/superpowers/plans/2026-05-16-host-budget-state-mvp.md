# Host Budget State MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the first durable host/domain budget state object for Frontier scheduling without replacing existing `ApexDomain` cooldown behavior.

**Architecture:** Keep `ApexDomain` as the compatibility surface for status, success/failure counters, and cooldown. Add `host_budget_states` as the scheduler-owned budget object keyed by `apex_domain_id`, have `FrontierRunner.run_next()` ensure a budget row exists for selected hosts, snapshot that row into `frontier_attempts`, and update the budget row on success/failure outcomes.

**Tech Stack:** Python 3.11, SQLAlchemy 2.x ORM, Alembic migrations, pytest unit tests.

---

### Task 1: Database Contract

**Files:**
- Modify: `tests/unit/test_db_models.py`
- Modify: `src/webarchiver/db/models.py`
- Create: `migrations/versions/0026_add_host_budget_states.py`

- [x] **Step 1: Write failing metadata tests**

Add tests asserting `host_budget_states` is registered, exposes scheduler budget columns, and migration `0026_add_host_budget_states` follows `0025_add_frontier_jobs_and_attempts`.

- [x] **Step 2: Run failing tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: FAIL because the new table and migration do not exist.

- [x] **Step 3: Add ORM model and migration**

Create `HostBudgetState` in `src/webarchiver/db/models.py`, and create migration `migrations/versions/0026_add_host_budget_states.py`.

- [x] **Step 4: Run metadata tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: PASS.

### Task 2: Runtime Budget State Updates

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write failing runner tests**

Add tests asserting selected runs create a `HostBudgetState`, attempt snapshots include `host_budget_state_id`, and success/failure outcomes update host budget counters and cooldown.

- [x] **Step 2: Run failing runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: FAIL because `FrontierRunner` does not persist or update host budget state yet.

- [x] **Step 3: Implement minimal host budget state integration**

Update `run_next()` to ensure a host budget row after selection, include it in attempt snapshots, and update it after domain success/failure recording.

- [x] **Step 4: Run runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: PASS.

### Task 3: Verification

**Files:**
- Verify: `tests/unit/test_db_models.py`
- Verify: `tests/unit/test_frontier_runner.py`
- Verify: all tests

- [x] **Step 1: Run focused tests**

Run: `pytest tests/unit/test_db_models.py tests/unit/test_frontier_runner.py -q`

Expected: PASS.

- [x] **Step 2: Run full tests**

Run: `pytest -q`

Expected: PASS.
