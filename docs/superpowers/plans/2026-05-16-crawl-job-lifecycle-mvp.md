# Crawl Job Lifecycle MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add minimal crawl job lifecycle controls so Frontier scheduling can create, list, pause, resume, finish, and run against explicit crawl jobs.

**Architecture:** Keep crawl jobs under the existing `/api/frontier` control plane rather than reintroducing the deleted `/api/crawl-jobs` product surface. Add lifecycle methods to `FrontierRunner`, route through `ArchiveService.run_next_frontier(..., crawl_job_id=...)`, and reject `run_next` for paused or finished explicit jobs.

**Tech Stack:** Python 3.11, FastAPI route functions, SQLAlchemy ORM, pytest unit tests.

---

### Task 1: Runner Lifecycle Methods

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [x] **Step 1: Write failing runner tests**

Add tests for creating, pausing, resuming, finishing crawl jobs, and rejecting `run_next(..., crawl_job_id=paused_id)`.

- [x] **Step 2: Run failing runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: FAIL because lifecycle methods and paused-job enforcement do not exist.

- [x] **Step 3: Implement runner lifecycle methods**

Add `create_crawl_job`, `list_crawl_jobs`, `pause_crawl_job`, `resume_crawl_job`, `finish_crawl_job`, and explicit job status checks.

- [x] **Step 4: Run runner tests**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: PASS.

### Task 2: Frontier API Surface

**Files:**
- Modify: `tests/unit/test_frontier_diagnostics.py`
- Modify: `tests/unit/test_app_route_mounts.py`
- Modify: `src/webarchiver/api/routes_frontier.py`
- Modify: `src/webarchiver/application/archive_service.py`

- [x] **Step 1: Write failing route tests**

Add tests for `/api/frontier/jobs`, lifecycle route functions, and `run-next` forwarding `crawl_job_id`.

- [x] **Step 2: Run failing route tests**

Run: `pytest tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: FAIL because job routes do not exist.

- [x] **Step 3: Implement route handlers**

Add route functions under `/api/frontier/jobs`, serialize `CrawlJob`, and pass `crawl_job_id` through `ArchiveService`.

- [x] **Step 4: Run route tests**

Run: `pytest tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: PASS.

### Task 3: Verification

**Files:**
- Verify: `tests/unit/test_frontier_runner.py`
- Verify: `tests/unit/test_frontier_diagnostics.py`
- Verify: `tests/unit/test_app_route_mounts.py`
- Verify: all tests

- [x] **Step 1: Run focused tests**

Run: `pytest tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py tests/unit/test_app_route_mounts.py -q`

Expected: PASS.

- [x] **Step 2: Run full tests**

Run: `pytest -q`

Expected: PASS.
