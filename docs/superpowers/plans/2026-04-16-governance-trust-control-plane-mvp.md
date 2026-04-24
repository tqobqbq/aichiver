# Governance / Trust Control Plane MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Introduce a platform-owned GovernanceService that centralizes trial recording, review, DDL-gate checks, rollback-to-trial, and trust-state queries while preserving the current database schema and keeping existing API routes unchanged.

**Architecture:** Add a narrow governance service layer that wraps the current helper behavior, then redirect ScriptContext’s trust-related delegation through that service instead of calling helper functions directly. Keep `script_helpers.py` as the internal implementation base for this phase, add only the smallest rollback operation needed, and defer route migration, new tables, and capability-policy expansion to later phases.

**Tech Stack:** Python 3.11+, SQLAlchemy ORM, existing script helper functions, pytest

---

## File Structure

### New files

- `src/webarchiver/governance.py`
  - platform-owned GovernanceService and trust-state helpers
- `tests/unit/test_governance.py`
  - focused tests for GovernanceService behavior and rollback semantics

### Modified files

- `src/webarchiver/script_context.py`
  - delegate trust-related methods to GovernanceService instead of directly to helper functions
- `tests/unit/test_script_context.py`
  - verify ScriptContext governance delegation now goes through GovernanceService

### Existing files to inspect during implementation

- `docs/superpowers/specs/2026-04-16-governance-trust-control-plane-mvp-design.md`
- `src/webarchiver/script_helpers.py`
- `src/webarchiver/db/models.py`
- `src/webarchiver/db/enums.py`
- `src/webarchiver/api/routes_scripts.py`
- `src/webarchiver/api/routes_review_dashboard.py`

## Task 1: Add the GovernanceService Read/Write Boundary

**Files:**
- Create: `src/webarchiver/governance.py`
- Test: `tests/unit/test_governance.py`

- [ ] **Step 1: Write the failing GovernanceService surface test**

```python
from webarchiver.governance import GovernanceService


def test_governance_service_exposes_phase_one_methods() -> None:
    service = GovernanceService()

    assert callable(service.record_trial)
    assert callable(service.get_trial_summary)
    assert callable(service.review_script)
    assert callable(service.can_enable_ddl)
    assert callable(service.rollback_to_trial)
    assert callable(service.get_trust_state)
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_governance_service_exposes_phase_one_methods -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'webarchiver.governance'`.

- [ ] **Step 3: Create the minimal service boundary**

```python
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.script_helpers import (
    ScriptHelperError,
    can_enable_real_ddl,
    get_script_trial_summary,
    record_script_trial,
    review_script,
)


@dataclass(slots=True)
class GovernanceService:
    def record_trial(
        self,
        db: Session,
        script_id: int,
        *,
        capture_kind: str,
        capture_id: int | None,
        success: bool,
        self_validation_passed: bool,
        validation_report_json: dict | None,
    ):
        return record_script_trial(
            db,
            script_id=script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
        )

    def get_trial_summary(self, db: Session, script_id: int) -> dict[str, object]:
        return get_script_trial_summary(db, script_id)

    def review_script(self, db: Session, script_id: int, *, review_note: str | None, activate: bool) -> dict[str, object]:
        return review_script(db, script_id, review_note=review_note, activate=activate)

    def can_enable_ddl(self, db: Session, script_id: int) -> bool:
        return can_enable_real_ddl(db, script_id)

    def rollback_to_trial(self, db: Session, script_id: int) -> dict[str, object]:
        raise NotImplementedError

    def get_trust_state(self, db: Session, script_id: int) -> dict[str, object]:
        return self.get_trial_summary(db, script_id)
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_governance_service_exposes_phase_one_methods -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/governance.py tests/unit/test_governance.py
git commit -m "feat: add governance service boundary"
```

## Task 2: Implement Trial Summary and Trust-State Queries

**Files:**
- Modify: `src/webarchiver/governance.py`
- Test: `tests/unit/test_governance.py`

- [ ] **Step 1: Write failing tests for summary and trust-state passthrough**

```python
from types import SimpleNamespace

from webarchiver.governance import GovernanceService


def test_get_trial_summary_returns_helper_summary(monkeypatch) -> None:
    service = GovernanceService()
    expected = {"script_id": 7, "status": "trial"}
    monkeypatch.setattr(
        "webarchiver.governance.get_script_trial_summary",
        lambda db, script_id: expected,
    )

    result = service.get_trial_summary(object(), 7)

    assert result is expected


def test_get_trust_state_reuses_trial_summary_shape(monkeypatch) -> None:
    service = GovernanceService()
    expected = {"script_id": 9, "status": "reviewed", "can_enable_real_ddl": False}
    monkeypatch.setattr(
        service,
        "get_trial_summary",
        lambda db, script_id: expected,
    )

    result = service.get_trust_state(object(), 9)

    assert result is expected
```

- [ ] **Step 2: Run the focused tests to verify behavior is incomplete or missing**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_get_trial_summary_returns_helper_summary tests/unit/test_governance.py::test_get_trust_state_reuses_trial_summary_shape -v
```

Expected: FAIL until the test file contains these tests and the service methods are locked to the helper behavior.

- [ ] **Step 3: Ensure the read methods are explicit and narrow**

Use this implementation rule in `src/webarchiver/governance.py`:

```python
def get_trial_summary(self, db: Session, script_id: int) -> dict[str, object]:
    return get_script_trial_summary(db, script_id)


def get_trust_state(self, db: Session, script_id: int) -> dict[str, object]:
    return self.get_trial_summary(db, script_id)
```

Do not add a second read model yet.

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_get_trial_summary_returns_helper_summary tests/unit/test_governance.py::test_get_trust_state_reuses_trial_summary_shape -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/governance.py tests/unit/test_governance.py
git commit -m "test: lock governance summary queries"
```

## Task 3: Implement Human Review and DDL Gate Delegation

**Files:**
- Modify: `src/webarchiver/governance.py`
- Test: `tests/unit/test_governance.py`

- [ ] **Step 1: Write failing tests for review and DDL-gate delegation**

```python
from webarchiver.governance import GovernanceService


def test_review_script_delegates_to_helper(monkeypatch) -> None:
    service = GovernanceService()
    expected = {"script_id": 7, "status": "active"}
    calls: list[tuple[object, int, str | None, bool]] = []

    monkeypatch.setattr(
        "webarchiver.governance.review_script",
        lambda db, script_id, review_note, activate: calls.append((db, script_id, review_note, activate)) or expected,
    )

    result = service.review_script(object(), 7, review_note="looks good", activate=True)

    assert result is expected
    assert calls == [(object(), 7, "looks good", True)]


def test_can_enable_ddl_delegates_to_helper(monkeypatch) -> None:
    service = GovernanceService()
    monkeypatch.setattr(
        "webarchiver.governance.can_enable_real_ddl",
        lambda db, script_id: True,
    )

    assert service.can_enable_ddl(object(), 7) is True
```

- [ ] **Step 2: Run the focused tests to verify they fail until the service behavior is pinned down**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_review_script_delegates_to_helper tests/unit/test_governance.py::test_can_enable_ddl_delegates_to_helper -v
```

Expected: FAIL until the tests and their helper delegation assertions are correctly wired.

- [ ] **Step 3: Keep review and DDL-gate logic as thin wrappers**

Use this implementation rule:

```python
def review_script(self, db: Session, script_id: int, *, review_note: str | None, activate: bool) -> dict[str, object]:
    return review_script(db, script_id, review_note=review_note, activate=activate)


def can_enable_ddl(self, db: Session, script_id: int) -> bool:
    return can_enable_real_ddl(db, script_id)
```

Do not move route behavior or status-mutation policy into this task beyond the existing helper semantics.

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_review_script_delegates_to_helper tests/unit/test_governance.py::test_can_enable_ddl_delegates_to_helper -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/governance.py tests/unit/test_governance.py
git commit -m "test: lock governance review delegation"
```

## Task 4: Implement Minimal Rollback to `TRIAL`

**Files:**
- Modify: `src/webarchiver/governance.py`
- Test: `tests/unit/test_governance.py`

- [ ] **Step 1: Write failing rollback tests against real script rows**

```python
from webarchiver.db.enums import ScriptStatus
from webarchiver.governance import GovernanceService


def test_rollback_to_trial_downgrades_active_script(db_session, crawler_script_factory) -> None:
    service = GovernanceService()
    script = crawler_script_factory(status=ScriptStatus.ACTIVE)

    summary = service.rollback_to_trial(db_session, script.id)

    db_session.refresh(script)
    assert script.status is ScriptStatus.TRIAL
    assert summary["status"] == "trial"


def test_rollback_to_trial_is_idempotent_for_trial_script(db_session, crawler_script_factory) -> None:
    service = GovernanceService()
    script = crawler_script_factory(status=ScriptStatus.TRIAL)

    summary = service.rollback_to_trial(db_session, script.id)

    db_session.refresh(script)
    assert script.status is ScriptStatus.TRIAL
    assert summary["status"] == "trial"
```

- [ ] **Step 2: Run the focused rollback tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_rollback_to_trial_downgrades_active_script tests/unit/test_governance.py::test_rollback_to_trial_is_idempotent_for_trial_script -v
```

Expected: FAIL because `rollback_to_trial()` is still unimplemented.

- [ ] **Step 3: Implement the minimal rollback behavior**

```python
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript


def rollback_to_trial(self, db: Session, script_id: int) -> dict[str, object]:
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise ScriptHelperError(f"Unknown script: {script_id}")
    if script.status is not ScriptStatus.TRIAL:
        script.status = ScriptStatus.TRIAL
        db.commit()
    return self.get_trust_state(db, script_id)
```

This rollback must:
- change only the script status
- preserve review metadata
- preserve trial history

- [ ] **Step 4: Run the focused rollback tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py::test_rollback_to_trial_downgrades_active_script tests/unit/test_governance.py::test_rollback_to_trial_is_idempotent_for_trial_script -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/governance.py tests/unit/test_governance.py
git commit -m "feat: add governance rollback to trial"
```

## Task 5: Move ScriptContext Trust Methods Behind GovernanceService

**Files:**
- Modify: `src/webarchiver/script_context.py`
- Modify: `tests/unit/test_script_context.py`
- Test: `tests/unit/test_governance.py`

- [ ] **Step 1: Write failing delegation tests for ScriptContext governance methods**

```python
from webarchiver.script_context import ScriptContext


def test_script_context_trial_methods_delegate_to_governance_service(monkeypatch) -> None:
    db = object()
    ctx = ScriptContext(db=db, script_id=7)
    calls: list[tuple[str, tuple]] = []

    class FakeGovernanceService:
        def record_trial(self, db_arg, script_id, **kwargs):
            calls.append(("record_trial", (db_arg, script_id, kwargs)))
            return "trial-row"

        def get_trial_summary(self, db_arg, script_id):
            calls.append(("get_trial_summary", (db_arg, script_id)))
            return {"script_id": script_id}

        def can_enable_ddl(self, db_arg, script_id):
            calls.append(("can_enable_ddl", (db_arg, script_id)))
            return True

    monkeypatch.setattr("webarchiver.script_context.GovernanceService", lambda: FakeGovernanceService())

    assert ctx.record_trial(capture_kind="get", capture_id=1, success=True, self_validation_passed=True, validation_report_json=None) == "trial-row"
    assert ctx.trial_summary() == {"script_id": 7}
    assert ctx.can_enable_real_ddl() is True
    assert calls == [
        ("record_trial", (db, 7, {"capture_kind": "get", "capture_id": 1, "success": True, "self_validation_passed": True, "validation_report_json": None})),
        ("get_trial_summary", (db, 7)),
        ("can_enable_ddl", (db, 7)),
    ]
```

- [ ] **Step 2: Run the focused delegation test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_script_context.py::test_script_context_trial_methods_delegate_to_governance_service -v
```

Expected: FAIL because ScriptContext still imports helper functions directly.

- [ ] **Step 3: Replace direct helper imports with GovernanceService delegation**

Use this implementation rule in `src/webarchiver/script_context.py`:

```python
from webarchiver.governance import GovernanceService


def can_enable_real_ddl(self) -> bool:
    return GovernanceService().can_enable_ddl(self.db, self.script_id)


def trial_summary(self) -> dict[str, object]:
    return GovernanceService().get_trial_summary(self.db, self.script_id)


def record_trial(self, *, capture_kind: str, capture_id: int | None, success: bool, self_validation_passed: bool, validation_report_json: dict | None):
    return GovernanceService().record_trial(
        self.db,
        self.script_id,
        capture_kind=capture_kind,
        capture_id=capture_id,
        success=success,
        self_validation_passed=self_validation_passed,
        validation_report_json=validation_report_json,
    )
```

Keep the non-governance helper delegation in `ScriptContext` unchanged.

- [ ] **Step 4: Run the focused delegation test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_script_context.py::test_script_context_trial_methods_delegate_to_governance_service -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/script_context.py tests/unit/test_script_context.py src/webarchiver/governance.py tests/unit/test_governance.py
git commit -m "refactor: route script context trust methods through governance service"
```

## Task 6: Run the Full Relevant Verification Set

**Files:**
- Test: `tests/unit/test_governance.py`
- Test: `tests/unit/test_script_context.py`
- Test: `tests/unit/test_script_service.py`
- Test: `tests/unit/test_routes_scripts.py`
- Test: `tests/unit/test_review_dashboard.py`

- [ ] **Step 1: Run the new governance test file**

Run:

```bash
python3 -m pytest tests/unit/test_governance.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the ScriptContext delegation test file**

Run:

```bash
python3 -m pytest tests/unit/test_script_context.py -v
```

Expected: PASS.

- [ ] **Step 3: Run route-level regression files that should remain behaviorally unchanged**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py tests/unit/test_routes_scripts.py tests/unit/test_review_dashboard.py -v
```

Expected: PASS.

- [ ] **Step 4: Run the full test suite as regression verification**

Run:

```bash
python3 -m pytest -q
```

Expected: PASS with the existing warning profile only.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/governance.py src/webarchiver/script_context.py tests/unit/test_governance.py tests/unit/test_script_context.py
git commit -m "test: verify governance control plane seam"
```

## Self-Review Checklist

### Spec coverage

- new GovernanceService: covered by Tasks 1-4
- consolidate trial/review/DDL-gate logic: covered by Tasks 1-3
- minimal rollback to TRIAL: covered by Task 4
- trust-state query surface: covered by Task 2 and Task 4
- ScriptContext delegation: covered by Task 5
- no DB schema changes: respected by file list and task scope
- no API route migration in this phase: respected by task scope; route tests only guard unchanged behavior
- helper functions remain internal implementation basis: respected by Tasks 1-3

### Placeholder scan

- No TODO/TBD placeholders remain
- Every task includes exact file paths, concrete test code, commands, and expected results

### Type consistency

- `GovernanceService` is the single service name throughout the plan
- `can_enable_ddl` is the canonical service method name
- `rollback_to_trial` is the canonical rollback method name
- `get_trust_state` is the canonical trust snapshot method name

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-04-16-governance-trust-control-plane-mvp.md`. Two execution options:

**1. Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration

**2. Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

Which approach?
