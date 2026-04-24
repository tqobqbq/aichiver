# Cross-layer Observability and Readiness Review MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a minimal backend readiness diagnostic surface that aggregates scheduler and governance signals into a soft Phase 2 handoff summary while preserving the existing detailed APIs.

**Architecture:** Add a narrow readiness aggregation module plus a new `/api/readiness` route, then make the smallest compatibility-preserving route updates needed so existing scheduler and governance drill-down surfaces expose fields that align with the readiness model. Keep all behavior read-only, compute `ready` / `not_ready` / `needs_review` from named checks, and lock the new contract with focused unit tests.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy ORM, existing ArchiveService/FrontierRunner/Governance helpers, pytest

---

## File Structure

### New files

- `src/webarchiver/readiness.py`
  - readiness aggregation helpers, named checks, and soft-status computation
- `src/webarchiver/api/routes_readiness.py`
  - `GET /api/readiness` route that returns the aggregated readiness payload
- `tests/unit/test_readiness.py`
  - focused tests for readiness aggregation and soft-status outcomes

### Modified files

- `src/webarchiver/api/app.py`
  - mount the new readiness route
- `src/webarchiver/api/routes_frontier.py`
  - add compatibility-preserving scheduler diagnostic fields that the readiness shape also uses
- `src/webarchiver/api/routes_overview.py`
  - expose small governance summary counts that stay useful outside the readiness route
- `tests/unit/test_frontier_diagnostics.py`
  - lock the added frontier route fields without changing existing semantics
- `tests/unit/test_overview_api.py`
  - lock the added overview governance summary fields
- `tests/unit/test_app_route_mounts.py`
  - assert `/api/readiness` is mounted

### Existing files to inspect during implementation

- `docs/superpowers/specs/2026-04-20-cross-layer-observability-readiness-review-mvp-design.md`
- `src/webarchiver/frontier_runner.py`
- `src/webarchiver/api/routes_executions.py`
- `src/webarchiver/api/routes_review_dashboard.py`
- `src/webarchiver/api/routes_scripts.py`
- `src/webarchiver/script_helpers.py`
- `src/webarchiver/db/models.py`
- `src/webarchiver/db/enums.py`

## Task 1: Add the readiness route contract

**Files:**
- Create: `src/webarchiver/api/routes_readiness.py`
- Modify: `src/webarchiver/api/app.py`
- Test: `tests/unit/test_readiness.py`
- Test: `tests/unit/test_app_route_mounts.py`

- [ ] **Step 1: Write the failing readiness route test**

```python
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import get_readiness


def test_readiness_route_returns_aggregated_payload() -> None:
    db = MagicMock()
    expected = {
        "scheduler": {"frontier_item_count": 2},
        "governance": {"script_count": 3},
        "readiness_summary": {
            "status": "needs_review",
            "reasons": ["active scripts need stronger trial evidence review"],
            "checks": {
                "scheduler_projection_available": True,
                "scheduler_domain_budget_visible": True,
                "governance_trial_surface_available": True,
                "governance_active_selection_visible": True,
                "phase2_attachment_points_documented": True,
            },
        },
    }

    with patch(
        "webarchiver.api.routes_readiness.build_readiness_snapshot",
        return_value=expected,
    ) as mock_build:
        result = get_readiness(db=db)

    assert result == expected
    mock_build.assert_called_once_with(db)
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_readiness_route_returns_aggregated_payload -v
```

Expected: FAIL with `ModuleNotFoundError: No module named 'webarchiver.api.routes_readiness'`.

- [ ] **Step 3: Create the minimal readiness route and mount it**

Create `src/webarchiver/api/routes_readiness.py`:

```python
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.readiness import build_readiness_snapshot

router = APIRouter(prefix="/api/readiness", tags=["readiness"])


@router.get("")
def get_readiness(db: Session = Depends(db_session)) -> dict[str, object]:
    return build_readiness_snapshot(db)
```

Update `src/webarchiver/api/app.py` imports and router mounting:

```python
from webarchiver.api.routes_readiness import router as readiness_router
```

```python
    app.include_router(readiness_router)
```

Add a temporary minimal helper in `src/webarchiver/readiness.py` so the route imports cleanly:

```python
from __future__ import annotations

from sqlalchemy.orm import Session


def build_readiness_snapshot(db: Session) -> dict[str, object]:
    _ = db
    return {
        "scheduler": {},
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }
```

- [ ] **Step 4: Add the route-mount test and run both tests to verify they pass**

Add to `tests/unit/test_app_route_mounts.py`:

```python
def test_app_routes_include_readiness_route() -> None:
    paths = {route.path for route in app.router.routes}
    assert "/api/readiness" in paths
```

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_readiness_route_returns_aggregated_payload tests/unit/test_app_route_mounts.py::test_app_routes_include_readiness_route -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/readiness.py src/webarchiver/api/routes_readiness.py src/webarchiver/api/app.py tests/unit/test_readiness.py tests/unit/test_app_route_mounts.py
git commit -m "feat: add readiness route scaffold"
```

## Task 2: Implement scheduler readiness aggregation

**Files:**
- Modify: `src/webarchiver/readiness.py`
- Test: `tests/unit/test_readiness.py`

- [ ] **Step 1: Write failing tests for scheduler aggregation**

Add to `tests/unit/test_readiness.py`:

```python
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.readiness import build_readiness_snapshot


def _projected_item(*, frontier_id: int, status: str, suppression_hint: str | None, cooldown_until):
    return SimpleNamespace(
        frontier_id=frontier_id,
        status=status,
        next_eligible_at=cooldown_until,
        apex_domain=SimpleNamespace(cooldown_until=cooldown_until),
        hints=SimpleNamespace(suppression_hint=suppression_hint),
    )


def test_build_readiness_snapshot_aggregates_scheduler_projection() -> None:
    db = MagicMock()
    projected = [
        _projected_item(frontier_id=1, status="queued", suppression_hint=None, cooldown_until=None),
        _projected_item(frontier_id=2, status="blocked", suppression_hint=None, cooldown_until="2026-04-20T00:00:00+00:00"),
        _projected_item(frontier_id=3, status="retry", suppression_hint="terminal-http", cooldown_until=None),
        _projected_item(frontier_id=4, status="revisit", suppression_hint="terminal-http", cooldown_until=None),
    ]

    with patch("webarchiver.readiness.FrontierRunner.project_frontier", return_value=projected):
        result = build_readiness_snapshot(db)

    assert result["scheduler"] == {
        "frontier_item_count": 4,
        "status_counts": {
            "queued": 1,
            "blocked": 1,
            "retry": 1,
            "revisit": 1,
        },
        "suppression_counts": {"terminal-http": 2},
        "cooldown_domain_count": 1,
        "projection_available": True,
        "domain_budget_visible": True,
    }
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_aggregates_scheduler_projection -v
```

Expected: FAIL because `build_readiness_snapshot()` still returns the temporary stub payload.

- [ ] **Step 3: Implement minimal scheduler aggregation**

Replace the stub in `src/webarchiver/readiness.py` with:

```python
from __future__ import annotations

from collections import Counter

from sqlalchemy.orm import Session

from webarchiver.frontier_runner import FrontierRunner


READINESS_CHECK_NAMES = (
    "scheduler_projection_available",
    "scheduler_domain_budget_visible",
    "governance_trial_surface_available",
    "governance_active_selection_visible",
    "phase2_attachment_points_documented",
)


def _empty_status_counts() -> dict[str, int]:
    return {
        "queued": 0,
        "blocked": 0,
        "retry": 0,
        "revisit": 0,
    }


def build_readiness_snapshot(db: Session) -> dict[str, object]:
    frontier_runner = FrontierRunner()
    projected = frontier_runner.project_frontier(db, limit=500, include_suppressed=True)
    status_counts = _empty_status_counts()
    suppression_counts: Counter[str] = Counter()
    cooldown_domain_count = 0

    for item in projected:
        if item.status in status_counts:
            status_counts[item.status] += 1
        if item.hints.suppression_hint is not None:
            suppression_counts[item.hints.suppression_hint] += 1
        if item.apex_domain.cooldown_until is not None:
            cooldown_domain_count += 1

    scheduler = {
        "frontier_item_count": len(projected),
        "status_counts": status_counts,
        "suppression_counts": dict(suppression_counts),
        "cooldown_domain_count": cooldown_domain_count,
        "projection_available": True,
        "domain_budget_visible": True,
    }
    governance = {}
    checks = {
        "scheduler_projection_available": scheduler["projection_available"],
        "scheduler_domain_budget_visible": scheduler["domain_budget_visible"],
        "governance_trial_surface_available": False,
        "governance_active_selection_visible": False,
        "phase2_attachment_points_documented": True,
    }
    return {
        "scheduler": scheduler,
        "governance": governance,
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": checks,
        },
    }
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_aggregates_scheduler_projection -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/readiness.py tests/unit/test_readiness.py
git commit -m "feat: add scheduler readiness aggregation"
```

## Task 3: Implement governance readiness aggregation

**Files:**
- Modify: `src/webarchiver/readiness.py`
- Test: `tests/unit/test_readiness.py`

- [ ] **Step 1: Write failing tests for governance aggregation**

Add to `tests/unit/test_readiness.py`:

```python
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.db.enums import ScriptStatus
from webarchiver.readiness import build_readiness_snapshot


class QueryStub:
    def __init__(self, rows):
        self._rows = rows

    def order_by(self, *_args, **_kwargs):
        return self

    def limit(self, _value):
        return self

    def all(self):
        return list(self._rows)


def test_build_readiness_snapshot_aggregates_governance_state() -> None:
    trial_rows = [
        SimpleNamespace(success=True, self_validation_passed=True),
        SimpleNamespace(success=False, self_validation_passed=False),
    ]
    script_rows = [
        SimpleNamespace(id=1, status=ScriptStatus.TRIAL, is_active=False, reviewed_at=None),
        SimpleNamespace(id=2, status=ScriptStatus.REVIEWED, is_active=False, reviewed_at=datetime.now(UTC)),
        SimpleNamespace(id=3, status=ScriptStatus.ACTIVE, is_active=True, reviewed_at=datetime.now(UTC)),
    ]

    db = MagicMock()

    def query_side_effect(model):
        if model.__name__ == "CrawlerScript":
            return QueryStub(script_rows)
        if model.__name__ == "ScriptTrial":
            return QueryStub(trial_rows)
        raise AssertionError(model.__name__)

    db.query.side_effect = query_side_effect

    with patch("webarchiver.readiness.FrontierRunner.project_frontier", return_value=[]), patch(
        "webarchiver.readiness.can_enable_real_ddl",
        side_effect=lambda _db, script_id: script_id == 3,
    ):
        result = build_readiness_snapshot(db)

    assert result["governance"] == {
        "script_count": 3,
        "active_script_count": 1,
        "status_counts": {
            "trial": 1,
            "reviewed": 1,
            "active": 1,
        },
        "recent_trial_summary": {
            "total": 2,
            "successful": 1,
            "failed": 1,
            "validated": 1,
        },
        "ddl_ready_script_count": 1,
        "trial_surface_available": True,
        "active_selection_visible": True,
        "gray_zone_count": 0,
    }
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_aggregates_governance_state -v
```

Expected: FAIL because the governance block is still empty.

- [ ] **Step 3: Implement minimal governance aggregation**

Extend `src/webarchiver/readiness.py` with:

```python
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript, ScriptTrial
from webarchiver.script_helpers import can_enable_real_ddl


def _governance_status_counts() -> dict[str, int]:
    return {
        "trial": 0,
        "reviewed": 0,
        "active": 0,
    }
```

Inside `build_readiness_snapshot()` after the scheduler block:

```python
    script_rows = db.query(CrawlerScript).order_by(CrawlerScript.id.asc()).all()
    trial_rows = db.query(ScriptTrial).order_by(ScriptTrial.id.desc()).limit(20).all()
    governance_status_counts = _governance_status_counts()
    active_script_count = 0
    ddl_ready_script_count = 0
    gray_zone_count = 0

    for script in script_rows:
        if script.status is ScriptStatus.TRIAL:
            governance_status_counts["trial"] += 1
        elif script.status is ScriptStatus.REVIEWED:
            governance_status_counts["reviewed"] += 1
        elif script.status is ScriptStatus.ACTIVE:
            governance_status_counts["active"] += 1

        if script.is_active:
            active_script_count += 1
        if can_enable_real_ddl(db, script.id):
            ddl_ready_script_count += 1
        if script.status is ScriptStatus.ACTIVE and script.reviewed_at is None:
            gray_zone_count += 1

    recent_trial_summary = {
        "total": len(trial_rows),
        "successful": sum(1 for row in trial_rows if row.success),
        "failed": sum(1 for row in trial_rows if not row.success),
        "validated": sum(1 for row in trial_rows if row.self_validation_passed),
    }
    governance = {
        "script_count": len(script_rows),
        "active_script_count": active_script_count,
        "status_counts": governance_status_counts,
        "recent_trial_summary": recent_trial_summary,
        "ddl_ready_script_count": ddl_ready_script_count,
        "trial_surface_available": True,
        "active_selection_visible": True,
        "gray_zone_count": gray_zone_count,
    }
```

Update `checks` creation to use the new governance block:

```python
    checks = {
        "scheduler_projection_available": scheduler["projection_available"],
        "scheduler_domain_budget_visible": scheduler["domain_budget_visible"],
        "governance_trial_surface_available": governance["trial_surface_available"],
        "governance_active_selection_visible": governance["active_selection_visible"],
        "phase2_attachment_points_documented": True,
    }
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_aggregates_governance_state -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/readiness.py tests/unit/test_readiness.py
git commit -m "feat: add governance readiness aggregation"
```

## Task 4: Implement soft readiness status computation

**Files:**
- Modify: `src/webarchiver/readiness.py`
- Test: `tests/unit/test_readiness.py`

- [ ] **Step 1: Write failing tests for `not_ready`, `needs_review`, and `ready`**

Add to `tests/unit/test_readiness.py`:

```python
from webarchiver.readiness import _compute_readiness_summary


def test_compute_readiness_summary_returns_not_ready_for_missing_critical_checks() -> None:
    result = _compute_readiness_summary(
        checks={
            "scheduler_projection_available": False,
            "scheduler_domain_budget_visible": True,
            "governance_trial_surface_available": True,
            "governance_active_selection_visible": True,
            "phase2_attachment_points_documented": True,
        },
        gray_zone_count=0,
    )

    assert result == {
        "status": "not_ready",
        "reasons": ["frontier projection is unavailable"],
        "checks": {
            "scheduler_projection_available": False,
            "scheduler_domain_budget_visible": True,
            "governance_trial_surface_available": True,
            "governance_active_selection_visible": True,
            "phase2_attachment_points_documented": True,
        },
    }


def test_compute_readiness_summary_returns_needs_review_for_gray_zone() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "phase2_attachment_points_documented": True,
    }

    result = _compute_readiness_summary(checks=checks, gray_zone_count=2)

    assert result == {
        "status": "needs_review",
        "reasons": ["active scripts need stronger trial evidence review"],
        "checks": checks,
    }


def test_compute_readiness_summary_returns_ready_when_all_checks_pass() -> None:
    checks = {
        "scheduler_projection_available": True,
        "scheduler_domain_budget_visible": True,
        "governance_trial_surface_available": True,
        "governance_active_selection_visible": True,
        "phase2_attachment_points_documented": True,
    }

    result = _compute_readiness_summary(checks=checks, gray_zone_count=0)

    assert result == {
        "status": "ready",
        "reasons": [
            "frontier projection is available",
            "domain cooldown state is visible",
            "trial evidence is visible",
            "active scripts are visible through stable governance state",
            "phase 2 attachment points are documented",
        ],
        "checks": checks,
    }
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_compute_readiness_summary_returns_not_ready_for_missing_critical_checks tests/unit/test_readiness.py::test_compute_readiness_summary_returns_needs_review_for_gray_zone tests/unit/test_readiness.py::test_compute_readiness_summary_returns_ready_when_all_checks_pass -v
```

Expected: FAIL because `_compute_readiness_summary()` does not exist.

- [ ] **Step 3: Implement the soft-status helper and use it**

Add to `src/webarchiver/readiness.py`:

```python
def _compute_readiness_summary(*, checks: dict[str, bool], gray_zone_count: int) -> dict[str, object]:
    critical_messages = {
        "scheduler_projection_available": "frontier projection is unavailable",
        "scheduler_domain_budget_visible": "domain cooldown state is not visible",
        "governance_trial_surface_available": "trial evidence is not visible",
        "governance_active_selection_visible": "active script selection is not visible",
    }

    missing = [message for name, message in critical_messages.items() if not checks[name]]
    if missing:
        return {
            "status": "not_ready",
            "reasons": missing,
            "checks": checks,
        }

    if gray_zone_count > 0:
        return {
            "status": "needs_review",
            "reasons": ["active scripts need stronger trial evidence review"],
            "checks": checks,
        }

    return {
        "status": "ready",
        "reasons": [
            "frontier projection is available",
            "domain cooldown state is visible",
            "trial evidence is visible",
            "active scripts are visible through stable governance state",
            "phase 2 attachment points are documented",
        ],
        "checks": checks,
    }
```

Replace the temporary `readiness_summary` construction in `build_readiness_snapshot()` with:

```python
    readiness_summary = _compute_readiness_summary(
        checks=checks,
        gray_zone_count=governance["gray_zone_count"],
    )
    return {
        "scheduler": scheduler,
        "governance": governance,
        "readiness_summary": readiness_summary,
    }
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_compute_readiness_summary_returns_not_ready_for_missing_critical_checks tests/unit/test_readiness.py::test_compute_readiness_summary_returns_needs_review_for_gray_zone tests/unit/test_readiness.py::test_compute_readiness_summary_returns_ready_when_all_checks_pass -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/readiness.py tests/unit/test_readiness.py
git commit -m "feat: add readiness soft-status checks"
```

## Task 5: Add scheduler compatibility fields to frontier diagnostics

**Files:**
- Modify: `src/webarchiver/api/routes_frontier.py`
- Test: `tests/unit/test_frontier_diagnostics.py`

- [ ] **Step 1: Write the failing frontier route tests for compatibility fields**

Add to `tests/unit/test_frontier_diagnostics.py`:

```python
def test_list_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=8,
        url="https://example.com/image.jpg",
        status="suppressed",
        priority=-20,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ):
        result = list_frontier(db=db)

    assert result["items"][0]["suppression_hint"] == "non-html-asset"


def test_diagnose_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=6,
        url="https://example.com/file.pdf",
        status="suppressed",
        priority=-10,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=5):
        result = diagnose_frontier(6, db=db)

    assert result["item"]["suppression_hint"] == "non-html-asset"
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_diagnostics.py::test_list_frontier_includes_suppression_hint_field tests/unit/test_frontier_diagnostics.py::test_diagnose_frontier_includes_suppression_hint_field -v
```

Expected: FAIL because the route payloads do not include `suppression_hint` yet.

- [ ] **Step 3: Add the compatibility fields without changing route purpose**

In `src/webarchiver/api/routes_frontier.py`, add `suppression_hint` to the serialized payloads:

```python
                "suppression_hint": item.hints.suppression_hint,
```

for `list_frontier()`, and:

```python
            "suppression_hint": item.hints.suppression_hint,
```

inside the `item` block returned by `diagnose_frontier()`.

Do not rename existing fields or change the route shape beyond this additive field.

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_frontier_diagnostics.py::test_list_frontier_includes_suppression_hint_field tests/unit/test_frontier_diagnostics.py::test_diagnose_frontier_includes_suppression_hint_field -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_frontier.py tests/unit/test_frontier_diagnostics.py
git commit -m "test: expose frontier suppression diagnostics"
```

## Task 6: Add governance summary fields to the overview route

**Files:**
- Modify: `src/webarchiver/api/routes_overview.py`
- Test: `tests/unit/test_overview_api.py`

- [ ] **Step 1: Write the failing overview route test**

Add to `tests/unit/test_overview_api.py`:

```python
def test_system_overview_includes_script_status_summary() -> None:
    script_rows = [
        SimpleNamespace(id=1, script_path="/scripts/a.py", status=SimpleNamespace(value="trial"), is_active=False),
        SimpleNamespace(id=2, script_path="/scripts/b.py", status=SimpleNamespace(value="reviewed"), is_active=False),
        SimpleNamespace(id=3, script_path="/scripts/c.py", status=SimpleNamespace(value="active"), is_active=True),
    ]

    counts = {
        "CrawlerScript": 3,
        "ApexDomain": 0,
        "GetCapture": 0,
        "PostCapture": 0,
    }
    recents = {
        "CrawlerScript": script_rows,
        "ApexDomain": [],
        "ScriptTrial": [],
    }

    class QueryStub:
        def __init__(self, model_name: str):
            self.model_name = model_name

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, _value: int):
            return self

        def all(self):
            return recents.get(self.model_name, [])

        def count(self):
            return counts[self.model_name]

    db = MagicMock()
    db.query.side_effect = lambda model: QueryStub(model.__name__)

    with patch(
        "webarchiver.api.routes_overview.service.frontier_runner.project_frontier",
        return_value=[],
    ):
        result = system_overview(db=db)

    assert result["governance"] == {
        "active_script_count": 1,
        "status_counts": {
            "trial": 1,
            "reviewed": 1,
            "active": 1,
        },
    }
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_overview_api.py::test_system_overview_includes_script_status_summary -v
```

Expected: FAIL because `system_overview()` does not return a `governance` block yet.

- [ ] **Step 3: Add the overview governance summary block**

In `src/webarchiver/api/routes_overview.py`, add a small helper and include the new block:

```python
def _script_status_counts(rows: list[object]) -> dict[str, int]:
    counts = {"trial": 0, "reviewed": 0, "active": 0}
    for row in rows:
        if row.status.value in counts:
            counts[row.status.value] += 1
    return counts
```

Then in `system_overview()` add:

```python
    governance = {
        "active_script_count": sum(1 for row in recent_scripts if row.is_active),
        "status_counts": _script_status_counts(recent_scripts),
    }
```

and return it as a new top-level block:

```python
        "governance": governance,
```

Do not remove or rename any existing `counts` or `recent` fields.

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_overview_api.py::test_system_overview_includes_script_status_summary -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_overview.py tests/unit/test_overview_api.py
git commit -m "feat: add overview governance summary"
```

## Task 7: Lock the full readiness contract end-to-end

**Files:**
- Modify: `tests/unit/test_readiness.py`
- Modify: `src/webarchiver/readiness.py`

- [ ] **Step 1: Write the failing end-to-end readiness snapshot test**

Add to `tests/unit/test_readiness.py`:

```python
def test_build_readiness_snapshot_returns_full_contract() -> None:
    db = MagicMock()
    projected = [
        _projected_item(frontier_id=1, status="queued", suppression_hint=None, cooldown_until=None),
    ]
    trial_rows = [SimpleNamespace(success=True, self_validation_passed=True)]
    script_rows = [
        SimpleNamespace(id=3, status=ScriptStatus.ACTIVE, is_active=True, reviewed_at=datetime.now(UTC)),
    ]

    class QueryStub:
        def __init__(self, rows):
            self._rows = rows

        def order_by(self, *_args, **_kwargs):
            return self

        def limit(self, _value):
            return self

        def all(self):
            return list(self._rows)

    def query_side_effect(model):
        if model.__name__ == "CrawlerScript":
            return QueryStub(script_rows)
        if model.__name__ == "ScriptTrial":
            return QueryStub(trial_rows)
        raise AssertionError(model.__name__)

    db.query.side_effect = query_side_effect

    with patch("webarchiver.readiness.FrontierRunner.project_frontier", return_value=projected), patch(
        "webarchiver.readiness.can_enable_real_ddl",
        return_value=True,
    ):
        result = build_readiness_snapshot(db)

    assert result == {
        "scheduler": {
            "frontier_item_count": 1,
            "status_counts": {
                "queued": 1,
                "blocked": 0,
                "retry": 0,
                "revisit": 0,
            },
            "suppression_counts": {},
            "cooldown_domain_count": 0,
            "projection_available": True,
            "domain_budget_visible": True,
        },
        "governance": {
            "script_count": 1,
            "active_script_count": 1,
            "status_counts": {
                "trial": 0,
                "reviewed": 0,
                "active": 1,
            },
            "recent_trial_summary": {
                "total": 1,
                "successful": 1,
                "failed": 0,
                "validated": 1,
            },
            "ddl_ready_script_count": 1,
            "trial_surface_available": True,
            "active_selection_visible": True,
            "gray_zone_count": 0,
        },
        "readiness_summary": {
            "status": "ready",
            "reasons": [
                "frontier projection is available",
                "domain cooldown state is visible",
                "trial evidence is visible",
                "active scripts are visible through stable governance state",
                "phase 2 attachment points are documented",
            ],
            "checks": {
                "scheduler_projection_available": True,
                "scheduler_domain_budget_visible": True,
                "governance_trial_surface_available": True,
                "governance_active_selection_visible": True,
                "phase2_attachment_points_documented": True,
            },
        },
    }
```

- [ ] **Step 2: Run the focused test to verify it fails if any contract piece is missing**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_returns_full_contract -v
```

Expected: FAIL until the aggregation output exactly matches the contract.

- [ ] **Step 3: Adjust the implementation to match the full contract exactly**

In `src/webarchiver/readiness.py`, make sure:

```python
    return {
        "scheduler": scheduler,
        "governance": governance,
        "readiness_summary": readiness_summary,
    }
```

and that all nested keys from the test are present every time, even when counts are zero.

Do not return optional shapes that disappear under zero-count cases.

- [ ] **Step 4: Run the focused test and then the full readiness-related test set**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py::test_build_readiness_snapshot_returns_full_contract -v
python3 -m pytest tests/unit/test_readiness.py tests/unit/test_frontier_diagnostics.py tests/unit/test_overview_api.py tests/unit/test_app_route_mounts.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/readiness.py tests/unit/test_readiness.py tests/unit/test_frontier_diagnostics.py tests/unit/test_overview_api.py tests/unit/test_app_route_mounts.py
git commit -m "test: lock readiness diagnostic contract"
```

## Task 8: Run the merged regression slice

**Files:**
- Modify: none
- Test: `tests/unit/test_readiness.py`
- Test: `tests/unit/test_frontier_diagnostics.py`
- Test: `tests/unit/test_execution_api.py`
- Test: `tests/unit/test_overview_api.py`
- Test: `tests/unit/test_review_dashboard.py`
- Test: `tests/unit/test_app_route_mounts.py`

- [ ] **Step 1: Run the merged route-level regression slice**

Run:

```bash
python3 -m pytest tests/unit/test_readiness.py tests/unit/test_frontier_diagnostics.py tests/unit/test_execution_api.py tests/unit/test_overview_api.py tests/unit/test_review_dashboard.py tests/unit/test_app_route_mounts.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the whole unit suite**

Run:

```bash
python3 -m pytest tests/unit -v
```

Expected: PASS.

- [ ] **Step 3: Commit the verification checkpoint**

```bash
git add docs/superpowers/plans/2026-04-20-cross-layer-observability-readiness-review-mvp.md
git commit -m "docs: record readiness implementation plan"
```
