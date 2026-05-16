# Host Budget Runtime Control v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make host budget state participate in runtime scheduling by enforcing per-host concurrency, tracking in-flight work, and recovering stale leases.

**Architecture:** Keep `ApexDomain` as the compatibility cooldown surface and use `HostBudgetState` as the scheduler-owned runtime control state. `FrontierRunner.run_next()` will acquire host budget capacity before claiming a lease, release it on every terminal outcome, and `expire_stale_leases()` will reconcile expired leases with attempts and host budgets.

**Tech Stack:** Python 3.11, SQLAlchemy 2.x ORM models, FastAPI route functions, pytest unit tests.

---

### Task 1: In-Flight Host Budget Enforcement

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write failing runner tests**

Add tests for these behaviors:

```python
def test_run_next_blocks_host_when_budget_is_at_allowed_concurrency() -> None:
    ...

def test_run_next_increments_and_releases_host_budget_in_flight_on_success() -> None:
    ...

def test_run_next_releases_host_budget_in_flight_on_exception() -> None:
    ...

def test_run_next_releases_host_budget_in_flight_on_trial_terminal_outcomes() -> None:
    ...
```

- [x] **Step 2: Run tests to verify RED**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: FAIL because `in_flight_count` and `allowed_concurrency` do not currently control selection.

- [x] **Step 3: Implement minimal runtime capacity control**

Update `FrontierRunner` so it:

```python
state = self._ensure_host_budget_state(db, chosen.apex_domain)
if state.in_flight_count >= state.allowed_concurrency:
    record blocked audit and return None
state.in_flight_count += 1
...
state.in_flight_count = max(0, state.in_flight_count - 1)
```

- [x] **Step 4: Run runner tests to verify GREEN**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: PASS.

### Task 2: Stale Lease Recovery

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `tests/unit/test_frontier_diagnostics.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write failing stale recovery tests**

Add tests for these behaviors:

```python
def test_expire_stale_leases_marks_matching_selected_attempts_expired() -> None:
    ...

def test_expire_stale_leases_releases_host_budget_in_flight_from_attempt_snapshot() -> None:
    ...
```

- [x] **Step 2: Run tests to verify RED**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py -q`

Expected: FAIL because stale lease expiry only marks leases.

- [x] **Step 3: Implement stale recovery**

Update `expire_stale_leases()` to mark related selected attempts as `expired`, fill their result and `finished_at`, and decrement the referenced host budget state when the attempt snapshot contains `host_budget_state_id`.

- [x] **Step 4: Run focused tests**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py -q`

Expected: PASS.

### Task 3: Documentation And Verification

**Files:**
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`
- Verify: `tests/unit/test_frontier_runner.py`
- Verify: `tests/unit/test_frontier_diagnostics.py`
- Verify: `tests/unit/test_db_models.py`

- [x] **Step 1: Update decision log**

Record that the accepted 5.2 v1 slice is host budget runtime control: concurrency enforcement, in-flight lifecycle, and stale lease recovery.

- [x] **Step 2: Run focused verification**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py tests/unit/test_db_models.py -q`

Expected: PASS.

- [x] **Step 3: Run full test suite**

Run: `pytest -q`

Expected: PASS.
