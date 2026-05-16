# Frontier Maturity Diagnostics Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose the new Frontier maturity objects through operator diagnostics endpoints.

**Architecture:** Keep diagnostics under `/api/frontier`, alongside existing leases and decision audits. Add read-only list endpoints for attempts, host budget states, and learning events using direct SQLAlchemy queries and lightweight serializers.

**Tech Stack:** Python 3.11, FastAPI route functions, SQLAlchemy ORM, pytest unit tests.

---

### Task 1: Route Contract

**Files:**
- Modify: `tests/unit/test_frontier_diagnostics.py`
- Modify: `tests/unit/test_app_route_mounts.py`
- Modify: `src/webarchiver/api/routes_frontier.py`

- [x] **Step 1: Write failing route tests**

Add tests for `/api/frontier/attempts`, `/api/frontier/host-budgets`, and `/api/frontier/learning-events`.

- [x] **Step 2: Run failing route tests**

Run: `pytest tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: FAIL because route functions and mounted paths do not exist.

- [x] **Step 3: Implement serializers and route handlers**

Add read-only serializers and route functions for `FrontierAttempt`, `HostBudgetState`, and `FrontierLearningEvent`.

- [x] **Step 4: Run route tests**

Run: `pytest tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: PASS.

### Task 2: Verification

**Files:**
- Verify: `tests/unit/test_frontier_diagnostics.py`
- Verify: `tests/unit/test_app_route_mounts.py`
- Verify: all tests

- [x] **Step 1: Run focused tests**

Run: `pytest tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: PASS.

- [x] **Step 2: Run full tests**

Run: `pytest -q`

Expected: PASS.
