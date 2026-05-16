# Frontier Scheduling Maturity MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the first Frontier maturity slice by separating crawl jobs and URL execution attempts from URL identity and topic frontier state.

**Architecture:** Keep `topic_frontier_states` as the topic scheduling state, keep `frontier_decision_audits` for no-selection and decision summaries, and add `crawl_jobs` plus `frontier_attempts` as durable execution facts. `FrontierRunner.run_next()` creates or uses an active crawl job, records one attempt only after a URL is selected, and updates that attempt with execution outcome and result metadata.

**Tech Stack:** Python 3.11, SQLAlchemy 2.x ORM, Alembic migrations, pytest unit tests.

---

### Task 1: Database Contract

**Files:**
- Modify: `tests/unit/test_db_models.py`
- Modify: `src/webarchiver/db/models.py`
- Create: `migrations/versions/0025_add_frontier_jobs_and_attempts.py`

- [x] **Step 1: Write failing metadata tests**

Add tests asserting `crawl_jobs` and `frontier_attempts` are registered, expose columns, and migration `0025_add_frontier_jobs_and_attempts` follows `0024_add_topic_frontier_state_table`.

- [x] **Step 2: Run failing tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: FAIL because the new tables and migration do not exist.

- [x] **Step 3: Add ORM models and migration**

Create `CrawlJob` and `FrontierAttempt` in `src/webarchiver/db/models.py`, and create migration `migrations/versions/0025_add_frontier_jobs_and_attempts.py`.

- [x] **Step 4: Run metadata tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: PASS.

### Task 2: Attempt Recording In `FrontierRunner`

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write failing runner tests**

Add tests asserting successful `run_next()` creates a default active `CrawlJob` and a `FrontierAttempt`, links the attempt to the selected URL/topic state/lease, and updates status/result on captured and failed outcomes.

- [x] **Step 2: Run failing runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: FAIL because `FrontierRunner` does not record attempts yet.

- [x] **Step 3: Implement minimal attempt recording**

Update `run_next()` to create or reuse a default active crawl job, create a `FrontierAttempt` after selection, set lease id after flush when available, and update attempt status/result in every return/raise path after execution.

- [x] **Step 4: Run runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: PASS.

### Task 3: Focused Regression Verification

**Files:**
- Verify: `tests/unit/test_db_models.py`
- Verify: `tests/unit/test_frontier_runner.py`
- Verify: `tests/unit/test_frontier_diagnostics.py`

- [x] **Step 1: Run focused tests**

Run: `pytest tests/unit/test_db_models.py tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py -q`

Expected: PASS.

- [x] **Step 2: Inspect diff**

Run: `git diff --stat`

Expected: Only docs, model, migration, frontier runner, and focused tests changed.
