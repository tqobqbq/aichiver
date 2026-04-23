# Domain Route Package HTTP API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add HTTP API endpoints for creating, reviewing, activating, rolling back, reloading, and listing domain route packages.

**Architecture:** One new route module `routes_route_packages.py` mounted at `/api/route-packages`, delegating to the existing `RoutePackageRepository` and `RoutePackageService`. A module-level `_route_registry` ref in `script_service.py` is exposed for reload.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy, pytest

---

## Task 1: Add route package API endpoints

**Files:**
- Create: `src/webarchiver/api/routes_route_packages.py`
- Modify: `src/webarchiver/api/app.py`
- Create: `tests/unit/test_route_packages_api.py`

- [ ] **Step 1: Write the failing API tests**

Create `tests/unit/test_route_packages_api.py`:

```python
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.routes_route_packages import (
    activate_route_package,
    create_route_package,
    list_route_packages,
    reload_route_registry,
    review_route_package,
    rollback_route_package,
)


def _row(**overrides):
    defaults = {
        "id": 1,
        "apex_domain_id": 3,
        "folder_id": 10,
        "status": "draft",
        "version": 1,
        "reviewed_at": None,
        "review_note": None,
        "enabled_at": None,
        "disabled_at": None,
        "created_at": None,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def test_api_routes_exist() -> None:
    assert callable(list_route_packages)
    assert callable(create_route_package)
    assert callable(review_route_package)
    assert callable(activate_route_package)
    assert callable(rollback_route_package)
    assert callable(reload_route_registry)


def test_list_route_packages_returns_rows() -> None:
    db = MagicMock()
    row = _row()
    query = MagicMock()
    query.order_by.return_value.all.return_value = [row]
    db.query.return_value = query

    result = list_route_packages(db=db)

    assert result == {
        "items": [
            {
                "id": 1,
                "apex_domain_id": 3,
                "folder_id": 10,
                "status": "draft",
                "version": 1,
                "reviewed_at": None,
                "review_note": None,
                "enabled_at": None,
                "disabled_at": None,
                "created_at": None,
            }
        ]
    }


def test_create_route_package_delegates_to_repository() -> None:
    db = MagicMock()
    created = _row(id=2, apex_domain_id=5, folder_id=20)
    repo = MagicMock()
    repo.create_package.return_value = created

    with patch("webarchiver.api.routes_route_packages.RoutePackageRepository", return_value=repo):
        result = create_route_package(db=db, payload=SimpleNamespace(apex_domain_id=5, folder_id=20))

    repo.create_package.assert_called_once_with(db, apex_domain_id=5, folder_id=20)
    assert result["id"] == 2
    assert result["status"] == "draft"


def test_review_route_package_delegates_to_service() -> None:
    db = MagicMock()
    reviewed = _row(status="reviewed")
    service = MagicMock()
    service.review_package.return_value = reviewed

    with patch("webarchiver.api.routes_route_packages.RoutePackageService", return_value=service):
        result = review_route_package(1, db=db, payload=SimpleNamespace(review_note="ok"))

    service.review_package.assert_called_once_with(db, 1, review_note="ok")
    assert result["status"] == "reviewed"


def test_activate_route_package_delegates_to_service() -> None:
    db = MagicMock()
    activated = _row(status="active")
    service = MagicMock()
    service.activate_package.return_value = activated

    with patch("webarchiver.api.routes_route_packages.RoutePackageService", return_value=service):
        result = activate_route_package(1, db=db)

    service.activate_package.assert_called_once_with(db, 1, review_note=None)
    assert result["status"] == "active"


def test_rollback_route_package_delegates_to_service() -> None:
    db = MagicMock()
    rolled_back = _row(status="active")
    service = MagicMock()
    service.rollback.return_value = rolled_back

    with patch("webarchiver.api.routes_route_packages.RoutePackageService", return_value=service):
        result = rollback_route_package(1, db=db)

    service.rollback.assert_called_once_with(db, 1)
    assert result["status"] == "active"


def test_reload_route_registry_reloads_and_returns_count() -> None:
    db = MagicMock()
    registry = MagicMock()
    registry._map = {1: 10, 2: 20}

    with patch("webarchiver.api.routes_route_packages._route_registry", registry):
        result = reload_route_registry(db=db)

    registry.reload.assert_called_once_with(db)
    assert result == {"status": "reloaded", "active_count": 2}
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_packages_api.py -v
```

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the API route module**

Create `src/webarchiver/api/routes_route_packages.py`:

```python
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.db.models import DomainRoutePackage
from webarchiver.route_packages.registry import _get_registry
from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.service import RoutePackageService

router = APIRouter(prefix="/api/route-packages", tags=["route-packages"])


class CreatePackageRequest(BaseModel):
    apex_domain_id: int
    folder_id: int


class ReviewRequest(BaseModel):
    review_note: str | None = None


def _serialize_package(row: object) -> dict[str, object]:
    return {
        "id": row.id,
        "apex_domain_id": row.apex_domain_id,
        "folder_id": row.folder_id,
        "status": row.status,
        "version": row.version,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "review_note": row.review_note,
        "enabled_at": row.enabled_at.isoformat() if row.enabled_at else None,
        "disabled_at": row.disabled_at.isoformat() if row.disabled_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("")
def list_route_packages(db: Session = Depends(db_session)) -> dict[str, list]:
    rows = db.query(DomainRoutePackage).order_by(DomainRoutePackage.apex_domain_id.asc(), DomainRoutePackage.version.desc()).all()
    return {"items": [_serialize_package(row) for row in rows]}


@router.post("")
def create_route_package(db: Session = Depends(db_session), payload: CreatePackageRequest = ...) -> dict[str, object]:
    repo = RoutePackageRepository(db)
    row = repo.create_package(db, apex_domain_id=payload.apex_domain_id, folder_id=payload.folder_id)
    return _serialize_package(row)


@router.post("/{package_id}/review")
def review_route_package(package_id: int, db: Session = Depends(db_session), payload: ReviewRequest = ...) -> dict[str, object]:
    service = RoutePackageService()
    row = service.review_package(db, package_id, review_note=payload.review_note)
    return _serialize_package(row)


@router.post("/{package_id}/activate")
def activate_route_package(package_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    service = RoutePackageService()
    row = service.activate_package(db, package_id, review_note=None)
    return _serialize_package(row)


@router.post("/{package_id}/rollback")
def rollback_route_package(package_id: int, db: Session = Depends(db_session)) -> dict[str, object]:
    service = RoutePackageService()
    row = service.rollback(db, package_id)
    return _serialize_package(row)


@router.post("/reload")
def reload_route_registry(db: Session = Depends(db_session)) -> dict[str, object]:
    registry = _get_registry()
    registry.reload(db)
    return {"status": "reloaded", "active_count": len(registry._map)}
```

Note: `_get_registry()` needs to be exported from `registry.py`. Add this function:

In `src/webarchiver/route_packages/registry.py`, add at the module level:

```python
_registry = RoutePackageRegistry()


def _get_registry() -> RoutePackageRegistry:
    return _registry
```

And update `script_service.py` to use `_get_registry()` instead of importing the class directly:

```python
from webarchiver.route_packages.registry import _get_registry

# Replace module-level _route_registry = RoutePackageRegistry() with:
# In execute_url, get registry via _get_registry()
```

In `src/webarchiver/script_service.py`, change:

```python
from webarchiver.route_packages.registry import RoutePackageRegistry

_route_registry = RoutePackageRegistry()
```

to:

```python
from webarchiver.route_packages.registry import _get_registry
```

and in `execute_url`, replace `_route_registry.resolve(...)` with `_get_registry().resolve(...)`.

Update `src/webarchiver/route_packages/__init__.py` to also export `_get_registry`.

Mount the router in `src/webarchiver/api/app.py`:

```python
from webarchiver.api.routes_route_packages import router as route_packages_router
app.include_router(route_packages_router)
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_packages_api.py tests/unit/test_script_service.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_route_packages.py src/webarchiver/api/app.py src/webarchiver/route_packages/registry.py src/webarchiver/route_packages/__init__.py src/webarchiver/script_service.py tests/unit/test_route_packages_api.py
git commit -m "feat: add route package HTTP API endpoints"
```

## Task 2: Run regression verification

**Files:**
- Modify: none

- [ ] **Step 1: Run the full unit suite**

Run:

```bash
python3 -m pytest tests/unit -v
```

Expected: PASS.

- [ ] **Step 2: Commit plan checkpoint**

```bash
git add docs/superpowers/plans/2026-04-24-domain-route-package-api.md
git commit -m "docs: record route package API plan"
```
