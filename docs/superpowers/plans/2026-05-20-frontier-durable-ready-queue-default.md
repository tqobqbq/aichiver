# Frontier Durable Ready Queue Default Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `frontier_ready_queue` the default `FrontierRunner.run_next()` execution source while preserving projection as bounded sync/backfill fallback.

**Architecture:** `run_next()` first delegates to `run_next_from_frontier_ready_queue()` with no explicit row id. If a row is claimed and executed, that result becomes the default response and carries durable-queue evidence. If no row is claimable, `run_next()` performs a bounded ready-queue sync and uses the existing projection execution path as compatibility fallback.

**Tech Stack:** Python 3.11, SQLAlchemy ORM, FastAPI route surface, pytest unit tests, PostgreSQL-compatible `FOR UPDATE SKIP LOCKED` claim primitive.

---

## File Map

- Modify `src/webarchiver/application/frontier.py`: split the old projection implementation into a private fallback helper, make public `run_next()` ready-queue-first, and update ready-queue payload limitations/evidence.
- Modify `tests/unit/test_frontier_runner.py`: add failing tests for default ready-queue-first behavior, fallback behavior, and default-source evidence.
- Modify `docs/architecture.md`, `docs/schema.md`, `docs/operator-quickstart.md`, and `docs/2026-05-16-external-research-synthesis-and-decisions.md`: replace "not default run-next path" wording with the new ready-queue default boundary.
- Modify `docs/external-project-research/README.md`: clean stale "next candidates" wording and note this round's durable queue decision.

## Task 1: Default `run_next()` Delegates To Ready Queue

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write the failing test**

Add a test that stubs `run_next_from_frontier_ready_queue()` to return a captured result and stubs `project_frontier()` to raise if called.

```python
def test_run_next_uses_frontier_ready_queue_before_projection() -> None:
    runner = FrontierRunner()
    db = Mock()
    ready_result = {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-queue-run-next-v1",
        "status": "captured",
        "default_run_next_source": "frontier_ready_queue",
    }
    runner.run_next_from_frontier_ready_queue = Mock(return_value=ready_result)  # type: ignore[method-assign]
    runner.project_frontier = Mock(side_effect=AssertionError("projection should not be called"))  # type: ignore[method-assign]

    assert runner.run_next(db, crawl_job_id=30) == ready_result
    runner.run_next_from_frontier_ready_queue.assert_called_once_with(db, crawl_job_id=30)
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_frontier_runner.py::test_run_next_uses_frontier_ready_queue_before_projection -q`

Expected: FAIL because current `run_next()` calls `project_frontier()`.

- [x] **Step 3: Implement minimal delegation**

In `src/webarchiver/application/frontier.py`, rename the old `run_next()` body to `_run_next_from_projection_fallback()`. Add a new public `run_next()`:

```python
def run_next(self, db: Session, *, crawl_job_id: int | None = None) -> dict[str, object] | None:
    ready_queue_result = self.run_next_from_frontier_ready_queue(db, crawl_job_id=crawl_job_id)
    if ready_queue_result is not None:
        return ready_queue_result
    return self._run_next_from_projection_fallback(db, crawl_job_id=crawl_job_id)
```

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_frontier_runner.py::test_run_next_uses_frontier_ready_queue_before_projection -q`

Expected: PASS.

## Task 2: Preserve Projection Fallback And Sync Queue

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write the failing test**

Add a test proving no ready row triggers bounded sync and then projection fallback.

```python
def test_run_next_syncs_ready_queue_before_projection_fallback() -> None:
    runner = FrontierRunner()
    db = Mock()
    fallback_result = {"status": "captured", "default_run_next_source": "runtime_projection_fallback"}
    runner.run_next_from_frontier_ready_queue = Mock(return_value=None)  # type: ignore[method-assign]
    runner.sync_frontier_ready_queue = Mock(return_value={"synced_count": 0})  # type: ignore[method-assign]
    runner._run_next_from_projection_fallback = Mock(return_value=fallback_result)  # type: ignore[attr-defined]

    assert runner.run_next(db, crawl_job_id=30) == fallback_result
    runner.sync_frontier_ready_queue.assert_called_once_with(db, limit=100)
    runner._run_next_from_projection_fallback.assert_called_once_with(db, crawl_job_id=30)
```

- [x] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_frontier_runner.py::test_run_next_syncs_ready_queue_before_projection_fallback -q`

Expected: FAIL until `run_next()` performs sync before fallback.

- [x] **Step 3: Implement sync-before-fallback**

Update public `run_next()`:

```python
def run_next(self, db: Session, *, crawl_job_id: int | None = None) -> dict[str, object] | None:
    ready_queue_result = self.run_next_from_frontier_ready_queue(db, crawl_job_id=crawl_job_id)
    if ready_queue_result is not None:
        return ready_queue_result
    self.sync_frontier_ready_queue(db, limit=100)
    ready_queue_result = self.run_next_from_frontier_ready_queue(db, crawl_job_id=crawl_job_id)
    if ready_queue_result is not None:
        return ready_queue_result
    return self._run_next_from_projection_fallback(db, crawl_job_id=crawl_job_id)
```

- [x] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_frontier_runner.py::test_run_next_syncs_ready_queue_before_projection_fallback -q`

Expected: PASS.

## Task 3: Add Default-Path Evidence

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write the failing test**

Add assertions to ready-queue execution success test:

```python
assert result["default_run_next_source"] == "frontier_ready_queue"
assert "not_default_run_next_path" not in result["limitations"]
```

Add an assertion to one projection fallback success test:

```python
assert result["default_run_next_source"] == "runtime_projection_fallback"
```

- [x] **Step 2: Run tests to verify failure**

Run:

```bash
pytest tests/unit/test_frontier_runner.py::test_run_next_from_frontier_ready_queue_executes_claimed_row_and_finishes_success tests/unit/test_frontier_runner.py::test_run_next_executes_highest_priority_item -q
```

Expected: FAIL because payload evidence still says the ready queue is not the default path and projection result lacks fallback evidence.

- [x] **Step 3: Update evidence**

In every `run_next_from_frontier_ready_queue()` terminal payload, add:

```python
"default_run_next_source": "frontier_ready_queue",
```

Remove `not_default_run_next_path` from limitations. In `_run_next_from_projection_fallback()`, before returning any non-`None` payload, add:

```python
payload["default_run_next_source"] = "runtime_projection_fallback"
```

- [x] **Step 4: Run tests to verify pass**

Run the two targeted tests again. Expected: PASS.

## Task 4: Update Documentation

**Files:**
- Modify: `docs/architecture.md`
- Modify: `docs/schema.md`
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`
- Modify: `docs/external-project-research/README.md`

- [x] **Step 1: Replace stale default-path claims**

Replace statements saying default `/api/frontier/run-next` has not switched to ready queue. New wording:

```markdown
Default `/api/frontier/run-next` is now ready-queue-first: it attempts `frontier_ready_queue` claim/execution first, then performs bounded projection sync and runtime projection fallback when no hot queue row is claimable.
```

- [x] **Step 2: Clean external research index**

Change "下一轮外部项目补充候选" to "已补齐和仍可补充的候选", and separate already-present directories from future candidates. Also note the actual path is `docs/external-project-research`.

- [x] **Step 3: Run documentation checks**

Run:

```bash
pytest tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py -q
```

Expected: PASS.

## Task 5: Full Targeted Verification

**Files:**
- No production edits unless tests expose a regression.

- [x] **Step 1: Run frontier tests**

Run:

```bash
pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py tests/unit/test_db_models.py -q
```

Expected: PASS.

- [x] **Step 2: Run related application/API tests**

Run:

```bash
pytest tests/unit/test_application_frontier_and_execution.py tests/unit/test_application_services.py tests/unit/test_app_route_mounts.py -q
```

Expected: PASS.

- [x] **Step 3: Inspect changed files**

Run:

```bash
git diff -- src/webarchiver/application/frontier.py tests/unit/test_frontier_runner.py docs/architecture.md docs/schema.md docs/operator-quickstart.md docs/2026-05-16-external-research-synthesis-and-decisions.md docs/external-project-research/README.md docs/superpowers/specs/2026-05-20-frontier-durable-ready-queue-default-design.md docs/superpowers/plans/2026-05-20-frontier-durable-ready-queue-default.md
```

Expected: diff shows only ready-queue defaulting, evidence, tests, and documentation updates.

## Self-Review

- Spec coverage: covers ready-queue-first default, projection fallback, evidence, docs, and tests.
- Placeholder scan: no placeholder tasks or vague "add tests" steps remain.
- Type consistency: method names match existing code: `run_next_from_frontier_ready_queue`, `sync_frontier_ready_queue`, and `run_next`.
