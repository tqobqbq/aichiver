# Frontier Learning Event MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add append-only Frontier learning events so automatic scheduling updates and human topic reviews can be recorded and reviewed later.

**Architecture:** Add `frontier_learning_events` as an append-only ledger that can point at URL, topic frontier state, crawl job, attempt, and host budget state records. `FrontierRunner` emits unreviewed automatic events for success/failure feedback, while `TopicReviewService.record_page_label()` emits reviewed human events containing before/after frontier state snapshots.

**Tech Stack:** Python 3.11, SQLAlchemy 2.x ORM, Alembic migrations, pytest unit tests.

---

### Task 1: Database Contract

**Files:**
- Modify: `tests/unit/test_db_models.py`
- Modify: `src/webarchiver/db/models.py`
- Create: `migrations/versions/0027_add_frontier_learning_events.py`

- [x] **Step 1: Write failing metadata tests**

Add tests asserting `frontier_learning_events` is registered, exposes append-only review and before/after columns, and migration `0027_add_frontier_learning_events` follows `0026_add_host_budget_states`.

- [x] **Step 2: Run failing tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: FAIL because the table and migration do not exist.

- [x] **Step 3: Add ORM model and migration**

Create `FrontierLearningEvent` in `src/webarchiver/db/models.py`, and create migration `migrations/versions/0027_add_frontier_learning_events.py`.

- [x] **Step 4: Run metadata tests**

Run: `pytest tests/unit/test_db_models.py -q`

Expected: PASS.

### Task 2: Runtime And Review Event Emission

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `tests/unit/test_topic_review.py`
- Modify: `src/webarchiver/application/frontier.py`
- Modify: `src/webarchiver/topic_review.py`

- [x] **Step 1: Write failing behavior tests**

Add tests asserting `FrontierRunner.run_next()` emits unreviewed automatic learning events and `TopicReviewService.record_page_label()` emits reviewed human learning events with before/after snapshots.

- [x] **Step 2: Run failing behavior tests**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_topic_review.py -q`

Expected: FAIL because no learning events are emitted yet.

- [x] **Step 3: Implement minimal event emission**

Add helper methods that append `FrontierLearningEvent` rows without changing existing state transitions.

- [x] **Step 4: Run behavior tests**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_topic_review.py -q`

Expected: PASS.

### Task 3: Verification

**Files:**
- Verify: `tests/unit/test_db_models.py`
- Verify: `tests/unit/test_frontier_runner.py`
- Verify: `tests/unit/test_topic_review.py`
- Verify: all tests

- [x] **Step 1: Run focused tests**

Run: `pytest tests/unit/test_db_models.py tests/unit/test_frontier_runner.py tests/unit/test_topic_review.py -q`

Expected: PASS.

- [x] **Step 2: Run full tests**

Run: `pytest -q`

Expected: PASS.
